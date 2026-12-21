package ghrest_test

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
)

type recorded struct {
	Method, Path, Query, Auth, Version string
	Body                               string
}

func server(t *testing.T, h func(w http.ResponseWriter, r *http.Request)) (*ghrest.Client, *[]recorded, *atomic.Int32) {
	t.Helper()
	var mu sync.Mutex
	var reqs []recorded
	var n atomic.Int32
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		mu.Lock()
		reqs = append(reqs, recorded{r.Method, r.URL.Path, r.URL.RawQuery, r.Header.Get("Authorization"), r.Header.Get("X-GitHub-Api-Version"), string(b)})
		mu.Unlock()
		n.Add(1)
		h(w, r)
	}))
	t.Cleanup(ts.Close)
	c := ghrest.New(ts.URL, "tok-123", ts.Client())
	return c, &reqs, &n
}

func TestRequestsAreGETWithAuthAndVersion(t *testing.T) {
	c, reqs, _ := server(t, func(w http.ResponseWriter, r *http.Request) { _, _ = w.Write([]byte(`{"jobs":[]}`)) })

	if _, err := c.ListJobs(context.Background(), "o/r", 7); err != nil {
		t.Fatal(err)
	}
	got := (*reqs)[0]
	if got.Method != "GET" || got.Path != "/repos/o/r/actions/runs/7/jobs" {
		t.Fatalf("unexpected request %+v", got)
	}
	if got.Auth != "Bearer tok-123" || got.Version == "" || got.Body != "" {
		t.Fatalf("missing auth or version header, or a body was sent: %+v", got)
	}
}

func TestInvalidRepoIsRejectedBeforeRequest(t *testing.T) {
	for _, repo := range []string{"", "o", "o/r/x", "../x", "o/r?x=1", "o/ r", "o/r#", "o/r@main"} {
		c, _, n := server(t, func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(204) })
		if _, err := c.ListJobs(context.Background(), repo, 1); !errors.Is(err, ghrest.ErrInvalidRepo) {
			t.Errorf("%q: got %v", repo, err)
		}
		if n.Load() != 0 {
			t.Errorf("%q: request sent", repo)
		}
	}
}

func TestNon2xxBecomesAPIErrorWithStatusAndNoBodyOrToken(t *testing.T) {
	c, _, _ := server(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(403)
		_, _ = w.Write([]byte(`{"message":"echo tok-123"}`))
	})
	_, err := c.ListJobs(context.Background(), "o/r", 7)
	var ae *ghrest.APIError
	if !errors.As(err, &ae) || ae.Status != 403 {
		t.Fatalf("want APIError 403, got %v", err)
	}
	if strings.Contains(err.Error(), "tok-123") {
		t.Fatalf("token in error: %v", err)
	}
}

func TestListJobsDecodesAttemptsAndRunner(t *testing.T) {
	c, reqs, _ := server(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"total_count":1,"jobs":[{"id":9,"run_id":7,"run_attempt":2,"name":"build","status":"in_progress","created_at":"2026-12-14T00:00:00Z","started_at":"2026-12-14T00:00:05Z","runner_name":"r-0","runner_id":3}]}`))
	})
	jobs, err := c.ListJobs(context.Background(), "o/r", 7)
	if err != nil || len(jobs) != 1 || jobs[0].RunAttempt != 2 || jobs[0].RunnerName != "r-0" || jobs[0].StartedAt.IsZero() {
		t.Fatalf("ListJobs: %+v %v", jobs, err)
	}
	if !strings.Contains((*reqs)[0].Query, "filter=all") {
		t.Fatalf("jobs must include earlier attempts: %+v", (*reqs)[0])
	}
}

func TestListJobsPaginates(t *testing.T) {
	c, _, n := server(t, func(w http.ResponseWriter, r *http.Request) {
		page, _ := strconv.Atoi(r.URL.Query().Get("page"))
		if page == 0 {
			page = 1
		}
		if page == 1 {
			jobs := make([]string, 100)
			for i := range jobs {
				jobs[i] = `{"id":` + strconv.Itoa(i+1) + `}`
			}
			_, _ = w.Write([]byte(`{"jobs":[` + strings.Join(jobs, ",") + `]}`))
			return
		}
		_, _ = w.Write([]byte(`{"jobs":[{"id":1000}]}`))
	})
	jobs, err := c.ListJobs(context.Background(), "o/r", 7)
	if err != nil || len(jobs) != 101 || n.Load() != 2 {
		t.Fatalf("jobs=%d reqs=%d err=%v", len(jobs), n.Load(), err)
	}
}

func TestListRepoRunsSinceUsesCreatedFilter(t *testing.T) {
	c, reqs, _ := server(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"workflow_runs":[{"id":1}]}`))
	})
	since := time.Date(2026, 12, 14, 1, 2, 3, 0, time.UTC)
	runs, err := c.ListRunsSince(context.Background(), "o/r", since)
	if err != nil || len(runs) != 1 {
		t.Fatal(runs, err)
	}
	got := (*reqs)[0]
	if got.Path != "/repos/o/r/actions/runs" || !strings.Contains(got.Query, "created=%3E%3D2026-12-14T01%3A02%3A03Z") {
		t.Fatalf("unexpected %+v", got)
	}
}

func TestRateLimitWaitsUntilResetWhenShort(t *testing.T) {
	now := time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	calls := 0
	c, _, n := server(t, func(w http.ResponseWriter, r *http.Request) {
		calls++
		if calls == 1 {
			w.Header().Set("X-RateLimit-Remaining", "0")
			w.Header().Set("X-RateLimit-Reset", strconv.FormatInt(now.Add(30*time.Second).Unix(), 10))
		}
		_, _ = w.Write([]byte(`{"id":1}`))
	})
	var slept time.Duration
	c.Now = func() time.Time { return now }
	c.Sleep = func(ctx context.Context, d time.Duration) error { slept += d; return nil }
	c.MaxRateWait = time.Minute

	for i := 0; i < 2; i++ {
		if _, err := c.ListJobs(context.Background(), "o/r", 1); err != nil {
			t.Fatal(err)
		}
	}
	if slept != 30*time.Second || n.Load() != 2 {
		t.Fatalf("slept=%v requests=%d", slept, n.Load())
	}
}

func TestRateLimitReturnsErrorWhenWaitTooLongAndSendsNothing(t *testing.T) {
	now := time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	calls := 0
	c, _, n := server(t, func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.Header().Set("X-RateLimit-Remaining", "0")
		w.Header().Set("X-RateLimit-Reset", strconv.FormatInt(now.Add(10*time.Minute).Unix(), 10))
		_, _ = w.Write([]byte(`{"id":1}`))
	})
	c.Now = func() time.Time { return now }
	c.Sleep = func(ctx context.Context, d time.Duration) error { t.Fatal("must not sleep"); return nil }
	c.MaxRateWait = time.Minute

	_, _ = c.ListJobs(context.Background(), "o/r", 1)
	_, err := c.ListJobs(context.Background(), "o/r", 1)
	if !errors.Is(err, ghrest.ErrRateLimited) {
		t.Fatalf("want ErrRateLimited, got %v", err)
	}
	if n.Load() != 1 {
		t.Fatalf("second request must not be sent, got %d", n.Load())
	}
}

func TestRateLimitPastResetIsNotBlocking(t *testing.T) {
	now := time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	c, _, n := server(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-RateLimit-Remaining", "0")
		w.Header().Set("X-RateLimit-Reset", strconv.FormatInt(now.Add(-time.Minute).Unix(), 10))
		_, _ = w.Write([]byte(`{"id":1}`))
	})
	c.Now = func() time.Time { return now }
	for i := 0; i < 2; i++ {
		if _, err := c.ListJobs(context.Background(), "o/r", 1); err != nil {
			t.Fatal(err)
		}
	}
	if n.Load() != 2 {
		t.Fatal("expired limit must not block")
	}
}

func TestNetworkErrorDoesNotLeakToken(t *testing.T) {
	c := ghrest.New("http://127.0.0.1:1", "tok-123", &http.Client{Timeout: time.Second})
	_, err := c.ListJobs(context.Background(), "o/r", 1)
	if err == nil || strings.Contains(err.Error(), "tok-123") {
		t.Fatalf("err=%v", err)
	}
}
