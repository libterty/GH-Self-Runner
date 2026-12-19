package nodeusage

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"math/big"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes/fake"
)

const testToken = "s3cr3t-token-value"

// fullBody is an excerpt of a kubelet summary: an 8-core, 8 GiB node with all PSI values 0 (which is what a kernel without PSI reports).
const fullBody = `{"node":{"nodeName":"n1",
 "cpu":{"usageNanoCores":2000000000,"usageCoreNanoSeconds":9,"psi":{"full":{"avg10":0},"some":{"avg10":0}}},
 "memory":{"availableBytes":2147483648,"workingSetBytes":6442450944,"psi":{"full":{"avg10":0},"some":{"avg10":0}}}}}`

const gib = int64(1) << 30

// fakeNodes returns fixed capacity and records which node was asked about.
type fakeNodes struct {
	c     Capacity
	err   error
	asked []string
}

func (f *fakeNodes) Capacity(_ context.Context, name string) (Capacity, error) {
	f.asked = append(f.asked, name)
	return f.c, f.err
}

func eightCores() *fakeNodes { return &fakeNodes{c: Capacity{MilliCPU: 8000, MemoryBytes: 8 * gib}} }

// newReader starts a TLS server with the handler and returns a Reader wired
// to trust it and to read testToken from a temp file.
func newReader(t *testing.T, h http.HandlerFunc, timeout time.Duration) *Reader {
	t.Helper()
	return newReaderWith(t, h, timeout, eightCores())
}

func newReaderWith(t *testing.T, h http.HandlerFunc, timeout time.Duration, nodes NodeCapacity) *Reader {
	t.Helper()
	srv := httptest.NewTLSServer(h)
	t.Cleanup(srv.Close)
	dir := t.TempDir()
	caPath := filepath.Join(dir, "ca.crt")
	pemBytes := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: srv.Certificate().Raw})
	if err := os.WriteFile(caPath, pemBytes, 0o600); err != nil {
		t.Fatal(err)
	}
	tokenPath := filepath.Join(dir, "token")
	if err := os.WriteFile(tokenPath, []byte(testToken+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return New(Config{BaseURL: srv.URL, TokenPath: tokenPath, CAPath: caPath, Timeout: timeout, Nodes: nodes})
}

func respond(status int, body string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}
}

func TestReadComputesUsageFromTheSummaryAndTheNodeCapacity(t *testing.T) {
	var gotAuth, gotPath, gotMethod string
	nodes := eightCores()
	r := newReaderWith(t, func(w http.ResponseWriter, req *http.Request) {
		gotAuth, gotPath, gotMethod = req.Header.Get("Authorization"), req.URL.Path, req.Method
		_, _ = w.Write([]byte(fullBody))
	}, 0, nodes)
	s := r.Read(context.Background())
	if s.Err != nil {
		t.Fatalf("unexpected err: %v", s.Err)
	}
	// 2 GiB ÷ 8 GiB = 25%; 2e9 nanocores ÷ (8 cores × 1e9) = 25%
	if s.MemoryAvailablePercent != 25 || s.CPUUsedPercent != 25 {
		t.Fatalf("got mem=%v cpu=%v", s.MemoryAvailablePercent, s.CPUUsedPercent)
	}
	if s.At.IsZero() {
		t.Fatal("At not set")
	}
	if gotAuth != "Bearer "+testToken {
		t.Fatalf("Authorization = %q", gotAuth)
	}
	if gotPath != "/stats/summary" || gotMethod != http.MethodGet {
		t.Fatalf("request = %s %s", gotMethod, gotPath)
	}
	if len(nodes.asked) != 1 || nodes.asked[0] != "n1" {
		t.Fatalf("capacity asked for %v, want the summary's nodeName n1", nodes.asked)
	}
}

func TestReadIgnoresZeroPSI(t *testing.T) {
	// When the kernel lacks PSI the psi values are all 0: the reading looks only at usage, so a busy node still reports busy.
	body := `{"node":{"nodeName":"n1","cpu":{"usageNanoCores":7600000000,"psi":{"some":{"avg10":0}}},
	 "memory":{"availableBytes":858993459,"psi":{"some":{"avg10":0}}}}}`
	s := newReader(t, respond(200, body), 0).Read(context.Background())
	if s.Err != nil || s.CPUUsedPercent != 95 || s.MemoryAvailablePercent >= 10.1 || s.MemoryAvailablePercent < 9.9 {
		t.Fatalf("got %+v", s)
	}
}

func TestReadZeroUsageIsValid(t *testing.T) {
	body := `{"node":{"nodeName":"n1","cpu":{"usageNanoCores":0},"memory":{"availableBytes":0}}}`
	s := newReader(t, respond(200, body), 0).Read(context.Background())
	if s.Err != nil || s.MemoryAvailablePercent != 0 || s.CPUUsedPercent != 0 {
		t.Fatalf("got %+v", s)
	}
}

func TestReadErrors(t *testing.T) {
	cases := map[string]string{
		"only psi":               `{"node":{"nodeName":"n1","cpu":{"psi":{"some":{"avg10":1}}},"memory":{"psi":{"some":{"avg10":1}}}}}`,
		"missing availableBytes": `{"node":{"nodeName":"n1","cpu":{"usageNanoCores":1},"memory":{"workingSetBytes":1}}}`,
		"missing usageNanoCores": `{"node":{"nodeName":"n1","cpu":{},"memory":{"availableBytes":1}}}`,
		"missing cpu":            `{"node":{"nodeName":"n1","memory":{"availableBytes":1}}}`,
		"missing memory":         `{"node":{"nodeName":"n1","cpu":{"usageNanoCores":1}}}`,
		"missing nodeName":       `{"node":{"cpu":{"usageNanoCores":1},"memory":{"availableBytes":1}}}`,
		"no node":                `{}`,
		"bad json":               `{"node":`,
		"empty body":             ``,
		"wrong type":             `{"node":{"nodeName":"n1","cpu":{"usageNanoCores":"x"}}}`,
		"negative number":        `{"node":{"nodeName":"n1","cpu":{"usageNanoCores":-1},"memory":{"availableBytes":1}}}`,
	}
	for name, body := range cases {
		t.Run(name, func(t *testing.T) {
			s := newReader(t, respond(200, body), 0).Read(context.Background())
			if s.Err == nil {
				t.Fatalf("expected error, got %+v", s)
			}
		})
	}
}

func TestReadFailsWhenTheNodeCapacityIsUnusable(t *testing.T) {
	cases := map[string]*fakeNodes{
		"lookup fails":       {err: errors.New("forbidden")},
		"zero memory":        {c: Capacity{MilliCPU: 8000}},
		"zero cpu":           {c: Capacity{MemoryBytes: 8 * gib}},
		"negative memory":    {c: Capacity{MilliCPU: 8000, MemoryBytes: -1}},
		"missing everything": {},
	}
	for name, nodes := range cases {
		t.Run(name, func(t *testing.T) {
			s := newReaderWith(t, respond(200, fullBody), 0, nodes).Read(context.Background())
			if s.Err == nil {
				t.Fatalf("expected error, got %+v", s)
			}
		})
	}
	t.Run("no source", func(t *testing.T) {
		s := newReaderWith(t, respond(200, fullBody), 0, nil).Read(context.Background())
		if s.Err == nil {
			t.Fatalf("expected error, got %+v", s)
		}
	})
}

func u64(v uint64) *uint64 { return &v }

func TestCompute(t *testing.T) {
	full := Capacity{MilliCPU: 4000, MemoryBytes: 1000}
	tests := []struct {
		name     string
		s        Stats
		c        Capacity
		mem, cpu float64
		wantErr  bool
	}{
		{"half and half", Stats{AvailableBytes: u64(500), UsageNanoCores: u64(2e9)}, full, 50, 50, false},
		{"idle", Stats{AvailableBytes: u64(1000), UsageNanoCores: u64(0)}, full, 100, 0, false},
		{"fractional cores", Stats{AvailableBytes: u64(1), UsageNanoCores: u64(250e6)}, Capacity{MilliCPU: 500, MemoryBytes: 4}, 25, 50, false},
		// availableBytes may be slightly larger than capacity (how cgroups count); report it as is, without clamping
		{"more available than capacity", Stats{AvailableBytes: u64(1250), UsageNanoCores: u64(0)}, full, 125, 0, false},
		{"no memory stat", Stats{UsageNanoCores: u64(1)}, full, 0, 0, true},
		{"no cpu stat", Stats{AvailableBytes: u64(1)}, full, 0, 0, true},
		{"zero memory capacity", Stats{AvailableBytes: u64(1), UsageNanoCores: u64(1)}, Capacity{MilliCPU: 1}, 0, 0, true},
		{"zero cpu capacity", Stats{AvailableBytes: u64(1), UsageNanoCores: u64(1)}, Capacity{MemoryBytes: 1}, 0, 0, true},
		{"negative cpu capacity", Stats{AvailableBytes: u64(1), UsageNanoCores: u64(1)}, Capacity{MilliCPU: -1, MemoryBytes: 1}, 0, 0, true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			mem, cpu, err := Compute(tt.s, tt.c)
			if (err != nil) != tt.wantErr {
				t.Fatalf("err = %v, wantErr %v", err, tt.wantErr)
			}
			if mem != tt.mem || cpu != tt.cpu {
				t.Fatalf("got mem=%v cpu=%v, want %v %v", mem, cpu, tt.mem, tt.cpu)
			}
		})
	}
}

func TestKubeNodesReadsTheCapacityNotTheAllocatable(t *testing.T) {
	node := &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{Name: "n1"},
		Status: corev1.NodeStatus{
			Capacity: corev1.ResourceList{
				corev1.ResourceCPU:    resource.MustParse("8"),
				corev1.ResourceMemory: resource.MustParse("8Gi"),
			},
			Allocatable: corev1.ResourceList{
				corev1.ResourceCPU:    resource.MustParse("7500m"),
				corev1.ResourceMemory: resource.MustParse("7Gi"),
			},
		},
	}
	nodes := KubeNodes{Client: fake.NewSimpleClientset(node)}
	c, err := nodes.Capacity(context.Background(), "n1")
	if err != nil {
		t.Fatal(err)
	}
	if c != (Capacity{MilliCPU: 8000, MemoryBytes: 8 * gib}) {
		t.Fatalf("capacity = %+v", c)
	}
	if _, err := nodes.Capacity(context.Background(), "other"); err == nil {
		t.Fatal("a missing node must be an error")
	}
	if c := CapacityOf(&corev1.Node{}); c != (Capacity{}) {
		t.Fatalf("empty node capacity = %+v, want zero", c)
	}
}

func TestReadHTTPStatusErrors(t *testing.T) {
	for _, code := range []int{401, 403, 404, 500} {
		// The body echoes the token to prove error text never carries it.
		s := newReader(t, respond(code, "denied "+testToken), 0).Read(context.Background())
		if s.Err == nil {
			t.Fatalf("status %d: expected error", code)
		}
		if strings.Contains(s.Err.Error(), testToken) {
			t.Fatalf("status %d: token leaked: %v", code, s.Err)
		}
		if !strings.Contains(s.Err.Error(), http.StatusText(code)) && !strings.Contains(s.Err.Error(), "status") {
			t.Fatalf("status %d: error lacks status info: %v", code, s.Err)
		}
	}
}

func TestReadTimeout(t *testing.T) {
	r := newReader(t, func(w http.ResponseWriter, req *http.Request) {
		select {
		case <-req.Context().Done():
		case <-time.After(5 * time.Second):
		}
	}, 100*time.Millisecond)
	start := time.Now()
	s := r.Read(context.Background())
	if s.Err == nil {
		t.Fatal("expected timeout error")
	}
	if time.Since(start) > 3*time.Second {
		t.Fatal("timeout not honored")
	}
	if strings.Contains(s.Err.Error(), testToken) {
		t.Fatalf("token leaked: %v", s.Err)
	}
}

func TestReadCancelledContext(t *testing.T) {
	r := newReader(t, respond(200, fullBody), 0)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if s := r.Read(ctx); s.Err == nil {
		t.Fatal("expected error")
	}
}

func TestReadFileErrors(t *testing.T) {
	r := newReader(t, respond(200, fullBody), 0)

	missingToken := *r
	missingToken.cfg.TokenPath = filepath.Join(t.TempDir(), "nope")
	if s := missingToken.Read(context.Background()); s.Err == nil {
		t.Fatal("missing token file should error")
	}

	emptyTok := filepath.Join(t.TempDir(), "token")
	_ = os.WriteFile(emptyTok, []byte("\n"), 0o600)
	empty := *r
	empty.cfg.TokenPath = emptyTok
	if s := empty.Read(context.Background()); s.Err == nil {
		t.Fatal("empty token should error")
	}

	badCA := filepath.Join(t.TempDir(), "ca.crt")
	_ = os.WriteFile(badCA, []byte("not a pem"), 0o600)
	bad := *r
	bad.cfg.CAPath = badCA
	if s := bad.Read(context.Background()); s.Err == nil {
		t.Fatal("bad CA should error")
	}
}

func TestReadRejectsUntrustedServer(t *testing.T) {
	r := newReader(t, respond(200, fullBody), 0)
	// httptest servers share one built-in cert, so make an unrelated CA.
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "other"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour), IsCA: true, BasicConstraintsValid: true}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	caPath := filepath.Join(t.TempDir(), "ca.crt")
	_ = os.WriteFile(caPath, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), 0o600)
	r.cfg.CAPath = caPath
	s := r.Read(context.Background())
	if s.Err == nil {
		t.Fatal("expected TLS verification error")
	}
	if strings.Contains(s.Err.Error(), testToken) {
		t.Fatalf("token leaked: %v", s.Err)
	}
}

func TestReadConnectionRefused(t *testing.T) {
	r := newReader(t, respond(200, fullBody), 0)
	r.cfg.BaseURL = "https://127.0.0.1:1"
	if s := r.Read(context.Background()); s.Err == nil {
		t.Fatal("expected connection error")
	}
}
