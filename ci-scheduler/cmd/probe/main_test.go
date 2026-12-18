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

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/queuetime"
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

func TestReconcileWindowIsAlignedToPeriodBoundaries(t *testing.T) {
	const period = 5 * time.Minute
	const lookback = 6 * time.Hour
	at := func(h, m, s int) time.Time { return time.Date(2026, 12, 14, h, m, s, 0, time.UTC) }

	// The example from issue #4: start delay differs between two cycles.
	first := reconcileWindow(at(10, 0, 10), period, lookback)
	second := reconcileWindow(at(10, 5, 40), period, lookback)

	if !first.From.Equal(at(9, 55, 0)) || !first.To.Equal(at(10, 0, 0)) {
		t.Fatalf("first window [%v, %v), want [09:55:00, 10:00:00)", first.From, first.To)
	}
	if !second.From.Equal(at(10, 0, 0)) || !second.To.Equal(at(10, 5, 0)) {
		t.Fatalf("second window [%v, %v), want [10:00:00, 10:05:00)", second.From, second.To)
	}
	if !first.To.Equal(second.From) {
		t.Fatalf("windows not contiguous: %v vs %v", first.To, second.From)
	}
	// A job that started at 10:00:20 sits in exactly one of the two windows.
	job := at(10, 0, 20)
	in := func(w queuetime.Window) bool { return !job.Before(w.From) && job.Before(w.To) }
	if in(first) || !in(second) {
		t.Fatalf("job at 10:00:20: first=%v second=%v, want only second", in(first), in(second))
	}
	// Since counts back from the aligned boundary (10:05), not from the start.
	if !second.Since.Equal(at(10, 5, 0).Add(-lookback)) {
		t.Fatalf("since %v, want 10:05:00 minus lookback", second.Since)
	}
}

// Since is counted back from the aligned boundary, not from the start time:
// with the shortest allowed lookback (equal to period) a start-based Since
// lands after From, and a run created just before the start drops out of
// both cycles (Greptile on #16: start 10:05:40, run created 10:00:20).
func TestReconcileWindowSinceNeverFallsInsideTheWindow(t *testing.T) {
	const period = 5 * time.Minute
	base := time.Date(2026, 12, 14, 10, 0, 0, 0, time.UTC)
	for _, lookback := range []time.Duration{period, 7 * time.Minute, 6 * time.Hour} {
		for jitter := time.Duration(0); jitter < period; jitter += 10 * time.Second {
			w := reconcileWindow(base.Add(period+jitter), period, lookback)
			if w.Since.After(w.From) {
				t.Fatalf("lookback %v, start +%v: Since %v is after From %v", lookback, jitter, w.Since, w.From)
			}
			if !w.Since.Equal(w.To.Add(-lookback)) {
				t.Fatalf("lookback %v, start +%v: Since %v, want To-lookback %v", lookback, jitter, w.Since, w.To.Add(-lookback))
			}
		}
	}
}

func TestReconcileWindowsTileForAnyJitterBelowOnePeriod(t *testing.T) {
	const period = 5 * time.Minute
	base := time.Date(2026, 12, 14, 10, 0, 0, 0, time.UTC)
	prev := reconcileWindow(base, period, time.Hour)
	for i := 1; i <= 50; i++ {
		jitter := time.Duration(i*37%300) * time.Second // 0 to 299s
		w := reconcileWindow(base.Add(time.Duration(i)*period+jitter), period, time.Hour)
		if !w.From.Equal(prev.To) || w.To.Sub(w.From) != period {
			t.Fatalf("cycle %d (+%v): [%v, %v) after [%v, %v)", i, jitter, w.From, w.To, prev.From, prev.To)
		}
		prev = w
	}
}

func TestRunReportsGapOverTheAlignedWindow(t *testing.T) {
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(500)
	}))
	defer ts.Close()
	start := time.Date(2026, 12, 14, 10, 5, 40, 0, time.UTC)
	opts := fastOpts(ts.URL)
	opts.HTTP = ts.Client()
	opts.Now = func() time.Time { return start }
	opts.Sleep = func(context.Context, time.Duration) error { return nil }

	e := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, "tok"), "PROBE_REPOS": "o/a", "PROBE_TIMEOUT": "1s"}
	var out, errb bytes.Buffer
	if code := run(context.Background(), env(e), &out, &errb, opts); code != 0 {
		t.Fatalf("exit %d: %s", code, errb.String())
	}
	if !strings.Contains(out.String(), `"event":"reconcile_gap"`) ||
		!strings.Contains(out.String(), `"from":"2026-12-14T10:00:00Z"`) ||
		!strings.Contains(out.String(), `"to":"2026-12-14T10:05:00Z"`) {
		t.Fatalf("want a gap over [10:00:00, 10:05:00):\n%s", out.String())
	}
}
