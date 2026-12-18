package psi

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"math/big"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const testToken = "s3cr3t-token-value"

const fullBody = `{"node":{"nodeName":"n1",
 "cpu":{"usageNanoCores":1,"psi":{"full":{"total":1,"avg10":1.5,"avg60":2,"avg300":3},"some":{"total":9,"avg10":42.25,"avg60":5,"avg300":6}}},
 "memory":{"workingSetBytes":1,"psi":{"full":{"total":1,"avg10":0.5,"avg60":0,"avg300":0},"some":{"total":9,"avg10":7.75,"avg60":1,"avg300":1}}}}}`

// newReader starts a TLS server with the handler and returns a Reader wired
// to trust it and to read testToken from a temp file.
func newReader(t *testing.T, h http.HandlerFunc, timeout time.Duration) *Reader {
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
	return New(Config{BaseURL: srv.URL, TokenPath: tokenPath, CAPath: caPath, Timeout: timeout})
}

func respond(status int, body string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}
}

func TestReadParsesSomeAvg10(t *testing.T) {
	var gotAuth, gotPath, gotMethod string
	r := newReader(t, func(w http.ResponseWriter, req *http.Request) {
		gotAuth, gotPath, gotMethod = req.Header.Get("Authorization"), req.URL.Path, req.Method
		_, _ = w.Write([]byte(fullBody))
	}, 0)
	s := r.Read(context.Background())
	if s.Err != nil {
		t.Fatalf("unexpected err: %v", s.Err)
	}
	if s.MemorySomeAvg10 != 7.75 || s.CPUSomeAvg10 != 42.25 {
		t.Fatalf("got mem=%v cpu=%v", s.MemorySomeAvg10, s.CPUSomeAvg10)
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
}

func TestReadZeroValuesAreValid(t *testing.T) {
	body := `{"node":{"cpu":{"psi":{"full":{},"some":{"avg10":0}}},"memory":{"psi":{"full":{},"some":{"avg10":0}}}}}`
	s := newReader(t, respond(200, body), 0).Read(context.Background())
	if s.Err != nil || s.MemorySomeAvg10 != 0 || s.CPUSomeAvg10 != 0 {
		t.Fatalf("got %+v", s)
	}
}

func TestReadErrors(t *testing.T) {
	cases := map[string]string{
		"no psi at all":      `{"node":{"cpu":{"usageNanoCores":1},"memory":{"workingSetBytes":1}}}`,
		"missing memory psi": `{"node":{"cpu":{"psi":{"full":{},"some":{"avg10":1}}},"memory":{}}}`,
		"missing cpu psi":    `{"node":{"memory":{"psi":{"full":{},"some":{"avg10":1}}}}}`,
		"missing some":       `{"node":{"cpu":{"psi":{"full":{}}},"memory":{"psi":{"full":{}}}}}`,
		"no node":            `{}`,
		"bad json":           `{"node":`,
		"empty body":         ``,
		"wrong type":         `{"node":{"cpu":{"psi":{"some":{"avg10":"x"}}}}}`,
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
