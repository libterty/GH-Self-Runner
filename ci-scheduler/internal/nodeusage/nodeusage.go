// Package nodeusage reads the node's memory and CPU usage so the listener can decide the slot limit.
//
// Usage comes from the kubelet summary API: the listener calls
// https://<node IP>:10250/stats/summary with its own ServiceAccount token. The API is authorized by "get" on "nodes/stats",
// so nodes/proxy is not needed. It uses node.memory.availableBytes and node.cpu.usageNanoCores
// (NodeStats in k8s.io/kubelet pkg/apis/stats/v1alpha1/types.go).
//
// The denominator is the Node object's status.capacity (the whole machine), not allocatable: kubelet computes
// availableBytes as whole-machine memory minus workingSet, and usageNanoCores is also whole-machine
// usage (system processes included), so the denominator must cover the same scope as the numerator. Using allocatable inflates the ratio,
// and CPU can even exceed 100%. Reading the Node object needs "get" on "nodes", which the listener's ClusterRole already has.
//
// PSI is not used: not every kernel has it (OrbStack does not), and when the kernel lacks PSI kubelet still returns
// the psi fields, all zero, which looks the same as "no pressure at all".
package nodeusage

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"os"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
)

const (
	// DefaultTokenPath is the ServiceAccount token inside the Pod.
	DefaultTokenPath = "/var/run/secrets/kubernetes.io/serviceaccount/token"
	// DefaultCAPath is the cluster CA inside the Pod.
	DefaultCAPath = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
	// DefaultTimeout bounds one read (kubelet plus the Node object).
	DefaultTimeout = 5 * time.Second

	summaryPath = "/stats/summary"
	// maxBody limits how many bytes of a response are parsed.
	maxBody = 16 << 20
)

// Sample is one reading, in percent. When Err is non-nil the other fields must not be used.
type Sample struct {
	// MemoryAvailablePercent = memory.availableBytes ÷ node memory capacity × 100.
	MemoryAvailablePercent float64
	// CPUUsedPercent = cpu.usageNanoCores ÷ (node CPU capacity × 1e9) × 100.
	CPUUsedPercent float64
	At             time.Time
	Err            error
}

// Capacity is the node's capacity (the Node object's status.capacity).
type Capacity struct {
	MilliCPU    int64
	MemoryBytes int64
}

// NodeCapacity reads capacity by node name.
type NodeCapacity interface {
	Capacity(ctx context.Context, nodeName string) (Capacity, error)
}

// Config says where kubelet is, how to connect to it, and where to read node capacity.
type Config struct {
	// BaseURL is the kubelet address, for example https://10.0.0.5:10250.
	BaseURL string
	// TokenPath and CAPath default to the ServiceAccount files inside the Pod.
	TokenPath string
	CAPath    string
	// Timeout defaults to DefaultTimeout.
	Timeout time.Duration
	// Nodes reads node capacity; required.
	Nodes NodeCapacity
}

// Reader reads node usage from one kubelet.
type Reader struct {
	cfg Config
}

// New returns a Reader, using defaults for unset fields.
func New(cfg Config) *Reader {
	if cfg.TokenPath == "" {
		cfg.TokenPath = DefaultTokenPath
	}
	if cfg.CAPath == "" {
		cfg.CAPath = DefaultCAPath
	}
	if cfg.Timeout <= 0 {
		cfg.Timeout = DefaultTimeout
	}
	return &Reader{cfg: cfg}
}

// Stats holds the node fields used from the summary; missing fields are nil.
type Stats struct {
	NodeName       string
	UsageNanoCores *uint64
	AvailableBytes *uint64
}

type summary struct {
	Node *struct {
		NodeName string `json:"nodeName"`
		CPU      *struct {
			UsageNanoCores *uint64 `json:"usageNanoCores"`
		} `json:"cpu"`
		Memory *struct {
			AvailableBytes *uint64 `json:"availableBytes"`
		} `json:"memory"`
	} `json:"node"`
}

// Read reads once. It does not panic; every failure goes into Sample.Err, and error messages contain neither the token nor response content.
func (r *Reader) Read(ctx context.Context) Sample {
	ctx, cancel := context.WithTimeout(ctx, r.cfg.Timeout)
	defer cancel()
	stats, err := r.fetch(ctx)
	if err != nil {
		return Sample{At: time.Now(), Err: err}
	}
	if r.cfg.Nodes == nil {
		return Sample{At: time.Now(), Err: errors.New("nodeusage: no node capacity source")}
	}
	if stats.NodeName == "" {
		return Sample{At: time.Now(), Err: errors.New("nodeusage: summary has no node.nodeName")}
	}
	c, err := r.cfg.Nodes.Capacity(ctx, stats.NodeName)
	if err != nil {
		return Sample{At: time.Now(), Err: fmt.Errorf("nodeusage: node capacity: %w", err)}
	}
	mem, cpu, err := Compute(stats, c)
	if err != nil {
		return Sample{At: time.Now(), Err: err}
	}
	return Sample{MemoryAvailablePercent: mem, CPUUsedPercent: cpu, At: time.Now()}
}

// Compute converts usage and capacity to percentages. A missing field, zero or negative capacity, or a non-finite result
// always returns an error (treated as a failed reading); it never divides by zero.
func Compute(s Stats, c Capacity) (memAvailablePercent, cpuUsedPercent float64, err error) {
	if s.AvailableBytes == nil {
		return 0, 0, errors.New("nodeusage: node.memory.availableBytes missing")
	}
	if s.UsageNanoCores == nil {
		return 0, 0, errors.New("nodeusage: node.cpu.usageNanoCores missing")
	}
	if c.MemoryBytes <= 0 {
		return 0, 0, fmt.Errorf("nodeusage: node memory capacity %d is not positive", c.MemoryBytes)
	}
	if c.MilliCPU <= 0 {
		return 0, 0, fmt.Errorf("nodeusage: node cpu capacity %dm is not positive", c.MilliCPU)
	}
	mem := float64(*s.AvailableBytes) / float64(c.MemoryBytes) * 100
	// 1 core = 1000m = 1e9 nanocores, so nanocores ÷ (milliCPU × 1e6).
	cpu := float64(*s.UsageNanoCores) / (float64(c.MilliCPU) * 1e6) * 100
	if math.IsNaN(mem) || math.IsInf(mem, 0) || math.IsNaN(cpu) || math.IsInf(cpu, 0) {
		return 0, 0, errors.New("nodeusage: usage is not a finite number")
	}
	return mem, cpu, nil
}

func (r *Reader) fetch(ctx context.Context) (Stats, error) {
	// The token is projected and rotated by kubelet, so re-read it every time.
	tokenBytes, err := os.ReadFile(r.cfg.TokenPath)
	if err != nil {
		return Stats{}, fmt.Errorf("nodeusage: read token file: %w", err)
	}
	token := strings.TrimSpace(string(tokenBytes))
	if token == "" {
		return Stats{}, errors.New("nodeusage: token file is empty")
	}
	caBytes, err := os.ReadFile(r.cfg.CAPath)
	if err != nil {
		return Stats{}, fmt.Errorf("nodeusage: read CA file: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caBytes) {
		return Stats{}, errors.New("nodeusage: CA file has no valid certificate")
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(r.cfg.BaseURL, "/")+summaryPath, nil)
	if err != nil {
		return Stats{}, fmt.Errorf("nodeusage: build request: %w", err)
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Accept", "application/json")

	transport := &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}}
	defer transport.CloseIdleConnections()
	resp, err := (&http.Client{Transport: transport}).Do(req)
	if err != nil {
		return Stats{}, fmt.Errorf("nodeusage: request failed: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return Stats{}, fmt.Errorf("nodeusage: kubelet returned status %d %s", resp.StatusCode, http.StatusText(resp.StatusCode))
	}

	var s summary
	if err := json.NewDecoder(http.MaxBytesReader(nil, resp.Body, maxBody)).Decode(&s); err != nil {
		return Stats{}, fmt.Errorf("nodeusage: decode summary: %w", err)
	}
	if s.Node == nil {
		return Stats{}, errors.New("nodeusage: summary has no node")
	}
	out := Stats{NodeName: s.Node.NodeName}
	if s.Node.CPU != nil {
		out.UsageNanoCores = s.Node.CPU.UsageNanoCores
	}
	if s.Node.Memory != nil {
		out.AvailableBytes = s.Node.Memory.AvailableBytes
	}
	return out, nil
}

// KubeNodes reads the Node object's status.capacity from the Kubernetes API.
type KubeNodes struct {
	Client kubernetes.Interface
}

// Capacity implements NodeCapacity.
func (k KubeNodes) Capacity(ctx context.Context, nodeName string) (Capacity, error) {
	node, err := k.Client.CoreV1().Nodes().Get(ctx, nodeName, metav1.GetOptions{})
	if err != nil {
		return Capacity{}, err
	}
	return CapacityOf(node), nil
}

// CapacityOf takes the Node's status.capacity; missing fields are 0 (Compute treats them as a failed reading).
func CapacityOf(node *corev1.Node) Capacity {
	var c Capacity
	if q, ok := node.Status.Capacity[corev1.ResourceCPU]; ok {
		c.MilliCPU = q.MilliValue()
	}
	if q, ok := node.Status.Capacity[corev1.ResourceMemory]; ok {
		c.MemoryBytes = q.Value()
	}
	return c
}
