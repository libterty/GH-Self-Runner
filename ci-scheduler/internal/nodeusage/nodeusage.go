// Package nodeusage 讀節點的記憶體與 CPU 使用率，給 listener 決定名額上限。
//
// 用量來自 kubelet 的 summary API：listener 用自己的 ServiceAccount token 打
// https://<節點 IP>:10250/stats/summary，這支 API 由 "nodes/stats" 的 "get" 授權，
// 不需要 nodes/proxy。取 node.memory.availableBytes 與 node.cpu.usageNanoCores
// （k8s.io/kubelet pkg/apis/stats/v1alpha1/types.go 的 NodeStats）。
//
// 分母是 Node 物件的 status.capacity（整台機器），不是 allocatable：kubelet 算
// availableBytes 時用的是整台機器的記憶體減掉 workingSet，usageNanoCores 也是整台
// 機器（含系統程序）的用量，分母要跟分子同一個範圍。用 allocatable 會把比例算高，
// CPU 甚至會超過 100%。讀 Node 物件用 "nodes" 的 "get"，listener 的 ClusterRole 已經有。
//
// 不用 PSI：不是每個核心都有（OrbStack 沒有），而且核心沒有 PSI 時 kubelet 照樣回
// psi 欄位但全是 0，看起來跟「完全沒有壓力」一樣。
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
	// DefaultTokenPath 是 Pod 裡的 ServiceAccount token。
	DefaultTokenPath = "/var/run/secrets/kubernetes.io/serviceaccount/token"
	// DefaultCAPath 是 Pod 裡的叢集 CA。
	DefaultCAPath = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
	// DefaultTimeout 是一次讀取（kubelet 加 Node 物件）的上限。
	DefaultTimeout = 5 * time.Second

	summaryPath = "/stats/summary"
	// maxBody 限制回應最多解析多少位元組。
	maxBody = 16 << 20
)

// Sample 是一次讀值，單位是百分比。Err 不是 nil 時其他欄位不能用。
type Sample struct {
	// MemoryAvailablePercent = memory.availableBytes ÷ 節點記憶體容量 × 100。
	MemoryAvailablePercent float64
	// CPUUsedPercent = cpu.usageNanoCores ÷（節點 CPU 容量 × 1e9）× 100。
	CPUUsedPercent float64
	At             time.Time
	Err            error
}

// Capacity 是節點的容量（Node 物件的 status.capacity）。
type Capacity struct {
	MilliCPU    int64
	MemoryBytes int64
}

// NodeCapacity 依節點名稱讀容量。
type NodeCapacity interface {
	Capacity(ctx context.Context, nodeName string) (Capacity, error)
}

// Config 說明 kubelet 在哪裡、怎麼連，以及去哪裡讀節點容量。
type Config struct {
	// BaseURL 是 kubelet 的位址，例如 https://10.0.0.5:10250。
	BaseURL string
	// TokenPath 與 CAPath 預設是 Pod 裡的 ServiceAccount 檔案。
	TokenPath string
	CAPath    string
	// Timeout 預設 DefaultTimeout。
	Timeout time.Duration
	// Nodes 讀節點容量，必填。
	Nodes NodeCapacity
}

// Reader 從一個 kubelet 讀節點使用率。
type Reader struct {
	cfg Config
}

// New 回傳 Reader，沒填的欄位用預設值。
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

// Stats 是 summary 裡用得到的節點欄位；缺的欄位是 nil。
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

// Read 讀一次。不會 panic；所有失敗都放在 Sample.Err，錯誤訊息不含 token 與回應內容。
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

// Compute 把用量與容量換成百分比。缺欄位、容量是 0 或負數、結果不是有限數字，
// 一律回錯誤（當成讀不到），不會除以 0。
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
	// 1 core = 1000m = 1e9 nanocores，所以 nanocores ÷ (milliCPU × 1e6)。
	cpu := float64(*s.UsageNanoCores) / (float64(c.MilliCPU) * 1e6) * 100
	if math.IsNaN(mem) || math.IsInf(mem, 0) || math.IsNaN(cpu) || math.IsInf(cpu, 0) {
		return 0, 0, errors.New("nodeusage: usage is not a finite number")
	}
	return mem, cpu, nil
}

func (r *Reader) fetch(ctx context.Context) (Stats, error) {
	// token 由 kubelet 投射並輪替，每次都重讀。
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

// KubeNodes 從 Kubernetes API 讀 Node 物件的 status.capacity。
type KubeNodes struct {
	Client kubernetes.Interface
}

// Capacity 實作 NodeCapacity。
func (k KubeNodes) Capacity(ctx context.Context, nodeName string) (Capacity, error) {
	node, err := k.Client.CoreV1().Nodes().Get(ctx, nodeName, metav1.GetOptions{})
	if err != nil {
		return Capacity{}, err
	}
	return CapacityOf(node), nil
}

// CapacityOf 取 Node 的 status.capacity；沒有的欄位是 0（Compute 會當成讀不到）。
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
