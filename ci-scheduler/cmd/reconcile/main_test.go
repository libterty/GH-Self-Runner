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
	"sync"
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
		"no token file var":   {"RECONCILE_REPOS": "o/a"},
		"missing token file":  {"GITHUB_TOKEN_FILE": "/nonexistent/x", "RECONCILE_REPOS": "o/a"},
		"empty token file":    {"GITHUB_TOKEN_FILE": tokenFile(t, " \n"), "RECONCILE_REPOS": "o/a"},
		"no repos":            {"GITHUB_TOKEN_FILE": good},
		"only commas":         {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": " , ,"},
		"bad repo":            {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": "../etc"},
		"ref is rejected":     {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": "o/a@dev"},
		"ref on second repo":  {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": "o/a,o/b@main"},
		"bad period":          {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": "o/a", "RECONCILE_PERIOD": "soon"},
		"zero period":         {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": "o/a", "RECONCILE_PERIOD": "0s"},
		"negative lookback":   {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": "o/a", "RECONCILE_LOOKBACK": "-1h"},
		"lookback < period":   {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": "o/a", "RECONCILE_PERIOD": "10m", "RECONCILE_LOOKBACK": "5m"},
		"token-like repo val": {"GITHUB_TOKEN_FILE": good, "RECONCILE_REPOS": sentinel},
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

func TestConfigReadsTheReconcileEnvNamesAndDefaults(t *testing.T) {
	base := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, "tok"), "RECONCILE_REPOS": " o/a, o/b ,,o/c "}
	c, err := loadConfig(env(base))
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(c.repos, ","); got != "o/a,o/b,o/c" {
		t.Fatalf("repos %q", got)
	}
	if c.period != 5*time.Minute || c.lookback != 6*time.Hour || c.scaleSetPrefix != "" {
		t.Fatalf("defaults: period %v lookback %v prefix %q", c.period, c.lookback, c.scaleSetPrefix)
	}

	base["RECONCILE_PERIOD"], base["RECONCILE_LOOKBACK"], base["RECONCILE_SCALE_SET_PREFIX"] = "10m", "12h", "ci-"
	if c, err = loadConfig(env(base)); err != nil {
		t.Fatal(err)
	}
	if c.period != 10*time.Minute || c.lookback != 12*time.Hour || c.scaleSetPrefix != "ci-" {
		t.Fatalf("overrides: period %v lookback %v prefix %q", c.period, c.lookback, c.scaleSetPrefix)
	}
}

func TestOldProbeEnvNamesAreIgnored(t *testing.T) {
	// PROBE_REPOS no longer configures anything: without RECONCILE_REPOS the run stops.
	e := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, "tok"), "PROBE_REPOS": "o/a", "PROBE_SCALE_SET_PREFIX": "ci-"}
	if _, err := loadConfig(env(e)); err == nil {
		t.Fatal("PROBE_REPOS must not be read")
	}
}

// Two repos: o/a has one job on its pool, o/b answers 500. The whole run may
// send GET requests only, always with the token in the Authorization header
// and nowhere else.
func TestFullRunOverTwoReposSendsOnlyGET(t *testing.T) {
	var mu sync.Mutex
	var seen []string
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		seen = append(seen, r.Method+" "+r.URL.Path)
		mu.Unlock()
		if r.Method != http.MethodGet {
			t.Errorf("non-GET request: %s %s", r.Method, r.URL.Path)
			w.WriteHeader(405)
			return
		}
		if r.Header.Get("Authorization") != "Bearer "+sentinel {
			t.Errorf("request without the bearer token: %s", r.URL.Path)
		}
		if strings.Contains(r.URL.String(), sentinel) || strings.Contains(r.Header.Get("User-Agent"), sentinel) {
			t.Errorf("token outside the Authorization header: %s", r.URL.String())
		}
		switch {
		case strings.HasPrefix(r.URL.Path, "/repos/o/b/"):
			w.WriteHeader(500)
			fmt.Fprint(w, sentinel)
		case strings.HasSuffix(r.URL.Path, "/actions/runs/7/jobs"):
			fmt.Fprint(w, `{"jobs":[{"id":70,"run_id":7,"run_attempt":1,"name":"lint","status":"completed","conclusion":"success",`+
				`"runner_id":3,"runner_name":"a-push-abcde","labels":["a-push"],`+
				`"created_at":"2026-12-13T23:57:30Z","started_at":"2026-12-13T23:58:00Z","completed_at":"2026-12-13T23:59:00Z"}]}`)
		case strings.HasSuffix(r.URL.Path, "/actions/runs"):
			fmt.Fprint(w, `{"workflow_runs":[{"id":7,"path":".github/workflows/ci.yml","event":"push",`+
				`"status":"completed","created_at":"2026-12-13T23:57:00Z"}]}`)
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
			w.WriteHeader(404)
		}
	}))
	defer ts.Close()

	// 00:02 aligns to 00:00; the window is [23:55, 00:00) and holds the job.
	e := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, sentinel+"\n"), "RECONCILE_REPOS": "o/a,o/b"}
	opts := fastOpts(ts.URL)
	opts.HTTP = ts.Client()
	start := time.Date(2026, 12, 14, 0, 2, 0, 0, time.UTC)
	opts.Now = func() time.Time { return start }
	var out, errb bytes.Buffer
	if code := run(context.Background(), env(e), &out, &errb, opts); code != 0 {
		t.Fatalf("exit %d, stderr %q", code, errb.String())
	}
	if strings.Contains(out.String(), sentinel) || strings.Contains(errb.String(), sentinel) {
		t.Fatalf("token leaked:\n%s\n%s", out.String(), errb.String())
	}
	if len(seen) == 0 {
		t.Fatal("no request was made")
	}
	for _, want := range []string{
		`"event":"job_queue_time"`, `"event":"reconcile_gap"`,
		`"event":"reconcile_cycle"`, `"gaps":1`, `"repos":2`,
	} {
		if !strings.Contains(out.String(), want) {
			t.Fatalf("stdout lacks %s:\n%s", want, out.String())
		}
	}
	if strings.Contains(out.String(), "probe") {
		t.Fatalf("a probe event came out of the reconcile run:\n%s", out.String())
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

	e := map[string]string{"GITHUB_TOKEN_FILE": tokenFile(t, "tok"), "RECONCILE_REPOS": "o/a"}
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
