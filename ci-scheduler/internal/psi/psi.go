// Package psi reads node-level Pressure Stall Information (PSI) from the
// kubelet summary API.
//
// The listener calls the kubelet at https://<node IP>:10250/stats/summary with
// its own ServiceAccount token. That endpoint is authorized by the
// "nodes/stats" "get" permission, so nodes/proxy is not needed.
//
// JSON field names follow k8s.io/kubelet pkg/apis/stats/v1alpha1/types.go
// (Kubernetes 1.34+): NodeStats.cpu and NodeStats.memory are CPUStats and
// MemoryStats, each with an optional "psi" PSIStats {full, some}; every
// PSIData has total, avg10, avg60 and avg300. Only some.avg10 is used here.
// The types were checked against the upstream source; the real kubelet
// response on the target k3s is still to be confirmed on a real host
// (待實機確認).
package psi

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"
)

const (
	// DefaultTokenPath is the in-Pod ServiceAccount token.
	DefaultTokenPath = "/var/run/secrets/kubernetes.io/serviceaccount/token"
	// DefaultCAPath is the in-Pod cluster CA bundle.
	DefaultCAPath = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
	// DefaultTimeout bounds one read.
	DefaultTimeout = 5 * time.Second

	summaryPath = "/stats/summary"
	// maxBody caps how much of the response is parsed.
	maxBody = 16 << 20
)

// Sample is one PSI reading. Values are percentages (some.avg10). When Err is
// non-nil the other fields must not be used. The shape matches
// capacity.Sample and is meant to be unified at integration time.
type Sample struct {
	MemorySomeAvg10 float64
	CPUSomeAvg10    float64
	At              time.Time
	Err             error
}

// Config says where and how to reach the kubelet.
type Config struct {
	// BaseURL is the kubelet address, e.g. https://10.0.0.5:10250.
	BaseURL string
	// TokenPath and CAPath default to the in-Pod ServiceAccount files.
	TokenPath string
	CAPath    string
	// Timeout defaults to DefaultTimeout.
	Timeout time.Duration
}

// Reader reads PSI from one kubelet.
type Reader struct {
	cfg Config
}

// New returns a Reader, filling in defaults.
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

type psiData struct {
	Avg10 *float64 `json:"avg10"`
}

type psiStats struct {
	Some *psiData `json:"some"`
}

type resourceStats struct {
	PSI *psiStats `json:"psi"`
}

type summary struct {
	Node *struct {
		CPU    *resourceStats `json:"cpu"`
		Memory *resourceStats `json:"memory"`
	} `json:"node"`
}

// Read fetches one sample. It never panics; every failure is in Sample.Err,
// and error text never contains the token or the response body.
func (r *Reader) Read(ctx context.Context) Sample {
	mem, cpu, err := r.fetch(ctx)
	if err != nil {
		return Sample{At: time.Now(), Err: err}
	}
	return Sample{MemorySomeAvg10: mem, CPUSomeAvg10: cpu, At: time.Now()}
}

func (r *Reader) fetch(ctx context.Context) (mem, cpu float64, err error) {
	// The token is projected and rotated by the kubelet, so read it each time.
	tokenBytes, err := os.ReadFile(r.cfg.TokenPath)
	if err != nil {
		return 0, 0, fmt.Errorf("psi: read token file: %w", err)
	}
	token := strings.TrimSpace(string(tokenBytes))
	if token == "" {
		return 0, 0, errors.New("psi: token file is empty")
	}
	caBytes, err := os.ReadFile(r.cfg.CAPath)
	if err != nil {
		return 0, 0, fmt.Errorf("psi: read CA file: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caBytes) {
		return 0, 0, errors.New("psi: CA file has no valid certificate")
	}

	ctx, cancel := context.WithTimeout(ctx, r.cfg.Timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(r.cfg.BaseURL, "/")+summaryPath, nil)
	if err != nil {
		return 0, 0, fmt.Errorf("psi: build request: %w", err)
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Accept", "application/json")

	transport := &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}}
	defer transport.CloseIdleConnections()
	resp, err := (&http.Client{Transport: transport}).Do(req)
	if err != nil {
		return 0, 0, fmt.Errorf("psi: request failed: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return 0, 0, fmt.Errorf("psi: kubelet returned status %d %s", resp.StatusCode, http.StatusText(resp.StatusCode))
	}

	var s summary
	if err := json.NewDecoder(http.MaxBytesReader(nil, resp.Body, maxBody)).Decode(&s); err != nil {
		return 0, 0, fmt.Errorf("psi: decode summary: %w", err)
	}
	if s.Node == nil {
		return 0, 0, errors.New("psi: summary has no node")
	}
	if mem, err = someAvg10(s.Node.Memory, "memory"); err != nil {
		return 0, 0, err
	}
	if cpu, err = someAvg10(s.Node.CPU, "cpu"); err != nil {
		return 0, 0, err
	}
	return mem, cpu, nil
}

func someAvg10(rs *resourceStats, name string) (float64, error) {
	if rs == nil || rs.PSI == nil || rs.PSI.Some == nil || rs.PSI.Some.Avg10 == nil {
		return 0, fmt.Errorf("psi: node.%s.psi.some.avg10 missing (kubelet too old or PSI disabled)", name)
	}
	return *rs.PSI.Some.Avg10, nil
}
