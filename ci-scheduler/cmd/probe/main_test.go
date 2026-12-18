package main

import (
	"bytes"
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const sentinel = "ghp_MAIN_SENTINEL_9876543210"

func env(m map[string]string) func(string) string { return func(k string) string { return m[k] } }

func tokenFile(t *testing.T, content string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

func fastOpts(url string) options {
	now := time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	return options{
		BaseURL: url,
		Now:     func() time.Time { return now },
		Sleep:   func(_ context.Context, d time.Duration) error { now = now.Add(d); return nil },
	}
}

func TestConfigErrorsExitNonZeroWithoutPrintingTheToken(t *testing.T) {
	good := tokenFile(t, sentinel+"\n")
	cases := map[string]map[string]string{
		"no token file var":   {"PROBE_REPOS": "o/a"},
		"missing token file":  {"GITHUB_TOKEN_FILE": "/nonexistent/x", "PROBE_REPOS": "o/a"},
		"empty token file":    {"GITHUB_TOKEN_FILE": tokenFile(t, " \n"), "PROBE_REPOS": "o/a"},
		"no repos":            {"GITHUB_TOKEN_FILE": good},
		"bad repo":            {"GITHUB_TOKEN_FILE": good, "PROBE_REPOS": "../etc"},
		"bad timeout":         {"GITHUB_TOKEN_FILE": good, "PROBE_REPOS": "o/a", "PROBE_TIMEOUT": "soon"},
		"zero poll interval":  {"GITHUB_TOKEN_FILE": good, "PROBE_REPOS": "o/a", "PROBE_POLL_INTERVAL": "0s"},
		"negative lookback":   {"GITHUB_TOKEN_FILE": good, "PROBE_REPOS": "o/a", "RECONCILE_LOOKBACK": "-1h"},
		"token-like repo val": {"GITHUB_TOKEN_FILE": good, "PROBE_REPOS": sentinel},
	}
	for name, e := range cases {
		t.Run(name, func(t *testing.T) {
			var out, errb bytes.Buffer
			code := run(context.Background(), env(e), &out, &errb, fastOpts("http://127.0.0.1:1"))
			if code == 0 {
				t.Fatal("want non-zero exit")
			}
			if out.Len() != 0 {
				t.Fatalf("config errors must not print events: %s", out.String())
			}
			if strings.Contains(errb.String(), sentinel) || errb.Len() == 0 {
				t.Fatalf("stderr: %q", errb.String())
			}
		})
	}
}

func TestOneRoundThenReconcileThenExitZeroAndTokenOnlyInAuthHeader(t *testing.T) {
	var paths []string
	badAuth := 0
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		paths = append(paths, r.Method+" "+r.URL.Path)
		if r.Header.Get("Authorization") != "Bearer "+sentinel {
			badAuth++
		}
		if strings.HasSuffix(r.URL.Path, "/dispatches") {
			w.WriteHeader(403)
			fmt.Fprint(w, sentinel)
			return
		}
		fmt.Fprint(w, `{"workflow_runs":[]}`)
	}))
	defer ts.Close()

	e := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, sentinel+"\n"), "PROBE_REPOS": "o/a, o/b@dev"}
	var out, errb bytes.Buffer
	opts := fastOpts(ts.URL)
	opts.HTTP = ts.Client()
	code := run(context.Background(), env(e), &out, &errb, opts)

	if code != 0 {
		t.Fatalf("exit %d, stderr %q", code, errb.String())
	}
	if strings.Contains(out.String(), sentinel) || strings.Contains(errb.String(), sentinel) {
		t.Fatalf("token leaked:\n%s\n%s", out.String(), errb.String())
	}
	if badAuth != 0 {
		t.Fatalf("%d requests without the right bearer token", badAuth)
	}
	if strings.Count(out.String(), `"event":"probe_sample"`) != 2 || strings.Count(out.String(), `"event":"probe_cycle"`) != 1 {
		t.Fatalf("stdout:\n%s", out.String())
	}
	// Reconcile ran after the probe and only touched the real runs listing.
	joined := strings.Join(paths, "\n")
	if !strings.Contains(joined, "GET /repos/o/a/actions/runs") || !strings.Contains(joined, "GET /repos/o/b/actions/runs") {
		t.Fatalf("reconcile did not run:\n%s", joined)
	}
	for _, p := range paths {
		if strings.Contains(p, "release") {
			t.Fatalf("unexpected workflow touched: %s", p)
		}
	}
}

func TestDispatchUsesConfiguredRefAndDefault(t *testing.T) {
	var bodies []string
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/dispatches") {
			b := new(bytes.Buffer)
			_, _ = b.ReadFrom(r.Body)
			bodies = append(bodies, b.String())
			w.WriteHeader(500)
			return
		}
		fmt.Fprint(w, `{"workflow_runs":[]}`)
	}))
	defer ts.Close()
	e := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, "tok"), "PROBE_REPOS": "o/a,o/b@dev"}
	opts := fastOpts(ts.URL)
	opts.HTTP = ts.Client()
	var out, errb bytes.Buffer
	run(context.Background(), env(e), &out, &errb, opts)
	if len(bodies) != 2 || !strings.Contains(bodies[0], `"ref":"main"`) || !strings.Contains(bodies[1], `"ref":"dev"`) {
		t.Fatalf("bodies %v", bodies)
	}
}

// A real job on o/a's pool two minutes ago covers it: no dispatch, a covered
// sample, and the default window and scale set names are wired in.
func TestARealJobOnThePoolCoversTheRepoWithoutDispatching(t *testing.T) {
	var paths []string
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		paths = append(paths, r.Method+" "+r.URL.Path)
		switch {
		case strings.HasSuffix(r.URL.Path, "/actions/runs/7/jobs"):
			fmt.Fprint(w, `{"jobs":[{"id":70,"run_id":7,"name":"lint","status":"in_progress","runner_name":"a-push-abcde",`+
				`"labels":["a-push"],"created_at":"2026-12-13T23:57:30Z","started_at":"2026-12-13T23:58:00Z"}]}`)
		case strings.HasSuffix(r.URL.Path, "/actions/runs"):
			fmt.Fprint(w, `{"workflow_runs":[{"id":7,"path":".github/workflows/ci.yml","event":"push",`+
				`"status":"in_progress","created_at":"2026-12-13T23:57:00Z","updated_at":"2026-12-13T23:58:00Z"}]}`)
		default:
			fmt.Fprint(w, `{"workflow_runs":[],"jobs":[]}`)
		}
	}))
	defer ts.Close()

	e := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, "tok"), "PROBE_REPOS": "o/a"}
	opts := fastOpts(ts.URL)
	opts.HTTP = ts.Client()
	var out, errb bytes.Buffer
	if code := run(context.Background(), env(e), &out, &errb, opts); code != 0 {
		t.Fatalf("exit %d, stderr %q", code, errb.String())
	}
	for _, p := range paths {
		if strings.HasSuffix(p, "/dispatches") {
			t.Fatalf("dispatched although a real job covers the repo:\n%s", strings.Join(paths, "\n"))
		}
	}
	if !strings.Contains(out.String(), `"result":"covered"`) {
		t.Fatalf("stdout:\n%s", out.String())
	}
}

func TestSkipWindowZeroTurnsSkippingOffAndBadValuesStop(t *testing.T) {
	base := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, "tok"), "PROBE_REPOS": "o/a"}
	with := func(k, v string) func(string) string {
		m := map[string]string{k: v}
		for kk, vv := range base {
			m[kk] = vv
		}
		return env(m)
	}
	c, err := loadConfig(with("PROBE_SKIP_WINDOW", "0"))
	if err != nil || c.skipWindow != 0 {
		t.Fatalf("PROBE_SKIP_WINDOW=0: %v, window %v", err, c.skipWindow)
	}
	if c, _ = loadConfig(env(base)); c.skipWindow != 10*time.Minute {
		t.Fatalf("default window %v, want 10m", c.skipWindow)
	}
	for _, bad := range []string{"-1m", "soon"} {
		if _, err := loadConfig(with("PROBE_SKIP_WINDOW", bad)); err == nil {
			t.Errorf("PROBE_SKIP_WINDOW=%q accepted", bad)
		}
	}
}
