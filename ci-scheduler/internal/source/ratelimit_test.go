package source

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strconv"
	"sync/atomic"
	"testing"
	"time"
)

var clock0 = time.Date(2026, 12, 14, 1, 0, 0, 0, time.UTC)

type testClock struct{ t time.Time }

func (c *testClock) now() time.Time { return c.t }

func newClockedClient(url string) (*restClient, *testClock) {
	c := newRESTClient("tok", url)
	clk := &testClock{t: clock0}
	c.now = clk.now
	return c, clk
}

func TestRateLimited429PausesPollingUntilRetryAfter(t *testing.T) {
	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		if hits.Load() == 1 {
			w.Header().Set("Retry-After", "120")
			http.Error(w, "slow down", http.StatusTooManyRequests)
			return
		}
		fmt.Fprint(w, `{"workflow_runs":[]}`)
	}))
	defer srv.Close()
	c, clk := newClockedClient(srv.URL)

	if _, err := c.queuedJobs(context.Background(), "o/r"); !errors.Is(err, ErrRateLimited) {
		t.Fatalf("err = %v, want ErrRateLimited", err)
	}
	clk.t = clk.t.Add(119 * time.Second)
	if _, err := c.queuedJobs(context.Background(), "o/r"); !errors.Is(err, ErrRateLimited) {
		t.Fatalf("err = %v, want still paused", err)
	}
	if hits.Load() != 1 {
		t.Fatalf("server hits = %d, want 1: no request while paused", hits.Load())
	}
	clk.t = clk.t.Add(2 * time.Second)
	if _, err := c.queuedJobs(context.Background(), "o/r"); err != nil {
		t.Fatalf("after Retry-After: %v", err)
	}
}

func TestRateLimited403WithEmptyQuotaPausesUntilReset(t *testing.T) {
	var hits atomic.Int32
	reset := clock0.Add(40 * time.Minute)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		w.Header().Set("X-RateLimit-Remaining", "0")
		w.Header().Set("X-RateLimit-Reset", strconv.FormatInt(reset.Unix(), 10))
		http.Error(w, "rate limit exceeded", http.StatusForbidden)
	}))
	defer srv.Close()
	c, clk := newClockedClient(srv.URL)

	if _, err := c.queuedJobs(context.Background(), "o/r"); !errors.Is(err, ErrRateLimited) {
		t.Fatalf("err = %v, want ErrRateLimited", err)
	}
	clk.t = reset.Add(-time.Minute)
	if _, err := c.queuedJobs(context.Background(), "o/r"); !errors.Is(err, ErrRateLimited) || hits.Load() != 1 {
		t.Fatalf("err = %v hits = %d, want paused with no request", err, hits.Load())
	}
	clk.t = reset.Add(time.Second)
	_, _ = c.queuedJobs(context.Background(), "o/r")
	if hits.Load() != 2 {
		t.Fatalf("hits = %d, want polling to resume after the reset", hits.Load())
	}
}

func TestPlain403IsAPermissionErrorNotARateLimit(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-RateLimit-Remaining", "4000")
		http.Error(w, "Resource not accessible", http.StatusForbidden)
	}))
	defer srv.Close()
	c, _ := newClockedClient(srv.URL)
	_, err := c.queuedJobs(context.Background(), "o/r")
	if err == nil || errors.Is(err, ErrRateLimited) {
		t.Fatalf("err = %v, want a plain 403 error", err)
	}
}

func TestLowRemainingPausesTheNextPollButFinishesThisOne(t *testing.T) {
	var hits atomic.Int32
	reset := clock0.Add(30 * time.Minute)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		w.Header().Set("X-RateLimit-Remaining", "10")
		w.Header().Set("X-RateLimit-Reset", strconv.FormatInt(reset.Unix(), 10))
		switch {
		case r.URL.Path == "/repos/o/r/actions/runs" && r.URL.Query().Get("status") == "queued":
			fmt.Fprint(w, `{"workflow_runs":[{"id":1}]}`)
		case r.URL.Path == "/repos/o/r/actions/runs":
			fmt.Fprint(w, `{"workflow_runs":[]}`)
		default:
			fmt.Fprint(w, `{"jobs":[{"id":11,"run_id":1,"status":"queued","labels":["x"]}]}`)
		}
	}))
	defer srv.Close()
	c, clk := newClockedClient(srv.URL)

	got, err := c.queuedJobs(context.Background(), "o/r")
	if err != nil || len(got) != 1 {
		t.Fatalf("got %v, %v: a poll under way must finish", got, err)
	}
	n := hits.Load()
	if _, err := c.queuedJobs(context.Background(), "o/r"); !errors.Is(err, ErrRateLimited) || hits.Load() != n {
		t.Fatalf("err = %v: the next poll must wait for the reset without a request", err)
	}
	clk.t = reset.Add(time.Second)
	if _, err := c.queuedJobs(context.Background(), "o/r"); err != nil {
		t.Fatal(err)
	}
}

func TestOneRunWithoutJobsIsSkipped(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/repos/o/r/actions/runs" && r.URL.Query().Get("status") == "queued":
			fmt.Fprint(w, `{"workflow_runs":[{"id":1},{"id":2}]}`)
		case r.URL.Path == "/repos/o/r/actions/runs":
			fmt.Fprint(w, `{"workflow_runs":[]}`)
		case r.URL.Path == "/repos/o/r/actions/runs/1/jobs":
			http.NotFound(w, r) // the run was deleted after it was listed
		default:
			fmt.Fprint(w, `{"jobs":[{"id":21,"run_id":2,"status":"queued","labels":["x"]}]}`)
		}
	}))
	defer srv.Close()
	got, err := newRESTClient("t", srv.URL).queuedJobs(context.Background(), "o/r")
	if err != nil {
		t.Fatalf("err = %v, want the 404 run skipped", err)
	}
	if len(got) != 1 || got[0].JobID != 21 {
		t.Fatalf("jobs = %+v, want only job 21", got)
	}
}

func TestUnchangedResponsesAreRevalidatedWithETag(t *testing.T) {
	var conditional, full atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		etag := `"v1-` + r.URL.Path + r.URL.Query().Get("status") + `"`
		if r.Header.Get("If-None-Match") == etag {
			conditional.Add(1)
			w.WriteHeader(http.StatusNotModified)
			return
		}
		full.Add(1)
		w.Header().Set("ETag", etag)
		switch {
		case r.URL.Path == "/repos/o/r/actions/runs" && r.URL.Query().Get("status") == "queued":
			fmt.Fprint(w, `{"workflow_runs":[{"id":1}]}`)
		case r.URL.Path == "/repos/o/r/actions/runs":
			fmt.Fprint(w, `{"workflow_runs":[]}`)
		default:
			fmt.Fprint(w, `{"jobs":[{"id":11,"run_id":1,"status":"queued","labels":["x"]}]}`)
		}
	}))
	defer srv.Close()
	c := newRESTClient("t", srv.URL)
	first, err := c.queuedJobs(context.Background(), "o/r")
	if err != nil {
		t.Fatal(err)
	}
	second, err := c.queuedJobs(context.Background(), "o/r")
	if err != nil {
		t.Fatal(err)
	}
	if len(second) != 1 || second[0].JobID != first[0].JobID {
		t.Fatalf("second = %+v, want the cached body decoded again", second)
	}
	if full.Load() != 3 || conditional.Load() != 3 {
		t.Fatalf("full=%d conditional=%d, want 3 and 3", full.Load(), conditional.Load())
	}
}
