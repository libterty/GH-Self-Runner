package source

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestQueuedJobsCollectsQueuedJobsOfQueuedAndInProgressRuns(t *testing.T) {
	var auth string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		auth = r.Header.Get("Authorization")
		switch {
		case r.URL.Path == "/repos/o/r/actions/runs" && r.URL.Query().Get("status") == "queued":
			fmt.Fprint(w, `{"workflow_runs":[{"id":1}]}`)
		case r.URL.Path == "/repos/o/r/actions/runs" && r.URL.Query().Get("status") == "in_progress":
			fmt.Fprint(w, `{"workflow_runs":[{"id":2},{"id":1}]}`)
		case r.URL.Path == "/repos/o/r/actions/runs/1/jobs":
			fmt.Fprint(w, `{"jobs":[{"id":11,"run_id":1,"status":"queued","labels":["r-pr"],"created_at":"2026-12-14T01:00:00Z"}]}`)
		case r.URL.Path == "/repos/o/r/actions/runs/2/jobs":
			fmt.Fprint(w, `{"jobs":[{"id":21,"run_id":2,"status":"in_progress","labels":["r-pr"],"created_at":"2026-12-14T01:01:00Z"},
				{"id":22,"run_id":2,"status":"queued","labels":["r-push"],"created_at":"2026-12-14T01:02:00Z"}]}`)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	c := newRESTClient("tok-secret", srv.URL)
	got, err := c.queuedJobs(context.Background(), "o/r")
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 || got[0].JobID != 11 || got[1].JobID != 22 {
		t.Fatalf("jobs = %+v, want job 11 then 22 (run 1 listed once)", got)
	}
	if want := time.Date(2026, 12, 14, 1, 0, 0, 0, time.UTC); !got[0].CreatedAt.Equal(want) || got[0].Labels[0] != "r-pr" {
		t.Fatalf("job 11 = %+v", got[0])
	}
	if auth != "Bearer tok-secret" {
		t.Fatalf("Authorization = %q", auth)
	}
}

func TestQueuedJobsErrorsDoNotLeakTheToken(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "echo "+r.Header.Get("Authorization"), http.StatusForbidden)
	}))
	defer srv.Close()
	_, err := newRESTClient("tok-secret", srv.URL).queuedJobs(context.Background(), "o/r")
	if err == nil || !strings.Contains(err.Error(), "403") {
		t.Fatalf("err = %v, want a 403", err)
	}
	if strings.Contains(err.Error(), "tok-secret") {
		t.Fatalf("error leaks the token: %v", err)
	}
}

func TestQueuedJobsRejectsBadRepo(t *testing.T) {
	for _, repo := range []string{"", "noslash", "/r", "o/"} {
		if _, err := newRESTClient("t", "http://x").queuedJobs(context.Background(), repo); err == nil {
			t.Errorf("repo %q accepted", repo)
		}
	}
}

func TestQueuedJobsPaginates(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/runs") {
			if r.URL.Query().Get("status") != "queued" {
				fmt.Fprint(w, `{"workflow_runs":[]}`)
				return
			}
			var runs []string
			for i := 0; i < perPage; i++ {
				if r.URL.Query().Get("page") == "1" {
					runs = append(runs, fmt.Sprintf(`{"id":%d}`, i+1))
				}
			}
			if r.URL.Query().Get("page") == "2" {
				runs = append(runs, `{"id":1000}`)
			}
			fmt.Fprintf(w, `{"workflow_runs":[%s]}`, strings.Join(runs, ","))
			return
		}
		fmt.Fprint(w, `{"jobs":[{"id":1,"run_id":1,"status":"completed"}]}`)
	}))
	defer srv.Close()
	if _, err := newRESTClient("t", srv.URL).queuedJobs(context.Background(), "o/r"); err != nil {
		t.Fatal(err)
	}
}

func TestMapSessionErrorMapsConflict(t *testing.T) {
	// The scaleset client wraps ConflictError for HTTP 409.
	err := mapSessionError(fmt.Errorf("x: %w", scalesetConflict()))
	if !isConflict(err) {
		t.Fatalf("err = %v, want ErrSessionConflict", err)
	}
	if isConflict(mapSessionError(fmt.Errorf("boom"))) {
		t.Fatal("a plain error must not map to conflict")
	}
}
