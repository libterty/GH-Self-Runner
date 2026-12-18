package probe_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/event"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/probe"
)

const sentinel = "ghp_SENTINEL_do_not_print_0123456789"

type fakeGitHub struct {
	mu       sync.Mutex
	requests []string
	handler  func(w http.ResponseWriter, r *http.Request, probeID string)
	lastID   string
}

func (g *fakeGitHub) start(t *testing.T) *ghrest.Client {
	t.Helper()
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		g.mu.Lock()
		defer g.mu.Unlock()
		g.requests = append(g.requests, r.Method+" "+r.URL.Path)
		if strings.HasSuffix(r.URL.Path, "/dispatches") {
			var b struct {
				Inputs map[string]string `json:"inputs"`
			}
			_ = json.NewDecoder(r.Body).Decode(&b)
			g.lastID = b.Inputs["probe_id"]
		}
		g.handler(w, r, g.lastID)
	}))
	t.Cleanup(ts.Close)
	return ghrest.New(ts.URL, sentinel, ts.Client())
}

func prober(api probe.API, out *bytes.Buffer, repos ...string) *probe.Prober {
	now := time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	var ts []probe.Target
	for _, r := range repos {
		ts = append(ts, probe.Target{Repo: r, Ref: "main"})
	}
	return &probe.Prober{
		API: api, Emit: event.New(out, func() time.Time { return now }, sentinel), Targets: ts,
		Timeout: 3 * time.Minute, PollInterval: time.Minute,
		Now:   func() time.Time { return now },
		Sleep: func(_ context.Context, d time.Duration) error { now = now.Add(d); return nil },
	}
}

func TestAllReposDispatch403StillYieldSampleForEveryRepo(t *testing.T) {
	g := &fakeGitHub{handler: func(w http.ResponseWriter, r *http.Request, _ string) {
		w.WriteHeader(403)
		fmt.Fprintf(w, `{"message":"Resource not accessible, token %s"}`, sentinel)
	}}
	var out bytes.Buffer
	prober(g.start(t), &out, "o/a", "o/b", "o/c").Run(context.Background())

	var samples, cycles int
	for _, line := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		var m map[string]any
		if err := json.Unmarshal([]byte(line), &m); err != nil {
			t.Fatal(err)
		}
		switch m["event"] {
		case "probe_sample":
			samples++
			if m["result"] != "dispatch_failed" || m["http_status"] != float64(403) {
				t.Errorf("unexpected %v", m)
			}
		case "probe_cycle":
			cycles++
			if m["repos"] != float64(3) || m["samples"] != float64(3) || m["failed"] != float64(3) {
				t.Errorf("cycle %v", m)
			}
		}
	}
	if samples != 3 || cycles != 1 {
		t.Fatalf("samples=%d cycles=%d\n%s", samples, cycles, out.String())
	}
	for _, r := range g.requests {
		if strings.Contains(r, "/cancel") {
			t.Fatalf("dispatch failure must not cancel: %v", g.requests)
		}
	}
}

func TestFullRoundWithSentinelTokenNeverPrintsIt(t *testing.T) {
	// Every response echoes the token, including errors, to prove that
	// neither the events nor any error string repeats it.
	g := &fakeGitHub{}
	g.handler = func(w http.ResponseWriter, r *http.Request, id string) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/dispatches"):
			w.WriteHeader(204)
		case strings.HasSuffix(r.URL.Path, "/cancel"):
			w.WriteHeader(500)
			fmt.Fprint(w, sentinel)
		case strings.Contains(r.URL.Path, "/workflows/ci-probe.yml/runs"):
			fmt.Fprintf(w, `{"workflow_runs":[{"id":42,"display_title":"ci-probe %s","path":".github/workflows/ci-probe.yml","event":"workflow_dispatch","status":"queued","created_at":"2026-12-14T00:00:00Z"}]}`, id)
		case strings.HasSuffix(r.URL.Path, "/jobs"):
			fmt.Fprint(w, `{"jobs":[]}`)
		default:
			fmt.Fprintf(w, `{"id":42,"display_title":"ci-probe %s","path":".github/workflows/ci-probe.yml","event":"workflow_dispatch","status":"queued"}`, id)
		}
	}
	client := g.start(t)
	var out bytes.Buffer
	p := prober(client, &out, "o/a")
	p.Run(context.Background())

	if !strings.Contains(out.String(), `"probe_cancel_failed"`) || !strings.Contains(out.String(), `"timeout"`) {
		t.Fatalf("scenario did not exercise timeout + failed cancel:\n%s", out.String())
	}
	if strings.Contains(out.String(), sentinel) {
		t.Fatalf("token on stdout:\n%s", out.String())
	}

	// Error strings from every client method on a 500-everything server.
	bad := &fakeGitHub{handler: func(w http.ResponseWriter, r *http.Request, _ string) {
		w.WriteHeader(500)
		fmt.Fprint(w, sentinel)
	}}
	c := bad.start(t)
	ctx := context.Background()
	var errs []error
	errs = append(errs, c.Dispatch(ctx, "o/a", ghrest.ProbeWorkflowFile, "main", nil))
	_, e := c.ListProbeRuns(ctx, "o/a")
	errs = append(errs, e)
	_, e = c.GetRun(ctx, "o/a", 1)
	errs = append(errs, e)
	_, e = c.ListJobs(ctx, "o/a", 1)
	errs = append(errs, e)
	errs = append(errs, c.CancelRun(ctx, "o/a", 1))
	_, e = c.ListRunsSince(ctx, "o/a", time.Now())
	errs = append(errs, e)
	errs = append(errs, c.Dispatch(ctx, "o/a", "release.yml", "main", nil))
	for _, err := range errs {
		if err == nil || strings.Contains(err.Error(), sentinel) {
			t.Errorf("bad error %v", err)
		}
	}
}
