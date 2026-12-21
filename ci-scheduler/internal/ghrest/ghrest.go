// Package ghrest is the smallest GitHub REST client the queue time reconciler
// needs. It is deliberately read-only: every request is a GET, there is no
// method that dispatches, cancels, re-runs or deletes anything, and the
// module's readonly_guard_test fails if one is added. The PAT behind it needs
// Actions read access only.
package ghrest

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	apiVersion = "2022-11-28"
	perPage    = 100
	maxPages   = 10
	// maxBody bounds how much of a response we are willing to decode.
	maxBody = 16 << 20
)

var (
	// ErrInvalidRepo is returned for a repo that is not "owner/name".
	ErrInvalidRepo = errors.New("ghrest: repo must be owner/name")
	// ErrRateLimited is returned when the rate limit is exhausted and the reset
	// is further away than MaxRateWait. No request is sent.
	ErrRateLimited = errors.New("ghrest: rate limit exhausted")
	// ErrTruncated is returned when a listing has more pages than we read.
	ErrTruncated = errors.New("ghrest: listing has more pages than the client reads")
)

var repoRE = regexp.MustCompile(`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`)

// APIError is a non-2xx response. It deliberately carries no response body.
type APIError struct {
	Method string
	Path   string
	Status int
}

func (e *APIError) Error() string {
	return fmt.Sprintf("github %s %s: HTTP %d", e.Method, e.Path, e.Status)
}

// Run is the subset of a workflow run the callers use.
type Run struct {
	ID           int64     `json:"id"`
	DisplayTitle string    `json:"display_title"`
	Path         string    `json:"path"`
	Event        string    `json:"event"`
	Status       string    `json:"status"`
	Conclusion   string    `json:"conclusion"`
	HeadBranch   string    `json:"head_branch"`
	RunAttempt   int       `json:"run_attempt"`
	CreatedAt    time.Time `json:"created_at"`
	// UpdatedAt moves when one of the run's jobs starts or ends.
	UpdatedAt time.Time `json:"updated_at"`
}

// Job is the subset of a workflow job the callers use. Time fields are zero
// when GitHub sends null.
type Job struct {
	ID          int64     `json:"id"`
	RunID       int64     `json:"run_id"`
	RunAttempt  int       `json:"run_attempt"`
	Name        string    `json:"name"`
	Status      string    `json:"status"`
	Conclusion  string    `json:"conclusion"`
	RunnerID    int64     `json:"runner_id"`
	RunnerName  string    `json:"runner_name"`
	CreatedAt   time.Time `json:"created_at"`
	StartedAt   time.Time `json:"started_at"`
	CompletedAt time.Time `json:"completed_at"`
	// Labels are the job's runs-on labels; on the shared pool that is the
	// scale set name.
	Labels []string `json:"labels"`
}

// RunnerTook reports whether a runner actually took the job. GitHub fills
// started_at on queued jobs too, so a runner and the status have to say it
// began.
func (j Job) RunnerTook() bool {
	if j.StartedAt.IsZero() || j.CreatedAt.IsZero() {
		return false
	}
	if j.RunnerID == 0 && j.RunnerName == "" {
		return false
	}
	return j.Status == "in_progress" || j.Status == "completed"
}

// Client talks to the GitHub REST API with a bearer token. Now, Sleep and
// MaxRateWait are injectable; the zero MaxRateWait means "never wait, return
// ErrRateLimited".
type Client struct {
	BaseURL     string
	Now         func() time.Time
	Sleep       func(ctx context.Context, d time.Duration) error
	MaxRateWait time.Duration

	token string
	http  *http.Client

	mu      sync.Mutex
	resetAt time.Time // zero when not rate limited
}

// New returns a Client. A nil httpClient uses a client with a 30s timeout.
func New(baseURL, token string, httpClient *http.Client) *Client {
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 30 * time.Second}
	}
	return &Client{BaseURL: baseURL, Now: time.Now, Sleep: SleepCtx, token: token, http: httpClient}
}

// SleepCtx sleeps for d or until ctx is done.
func SleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

// CheckRepo returns ErrInvalidRepo unless repo is a plain owner/name that
// cannot climb out of /repos/{owner}/{repo}. The "owner/name@ref" form is not
// accepted.
func CheckRepo(repo string) error {
	if !repoRE.MatchString(repo) {
		return ErrInvalidRepo
	}
	// "." and "..", as either part, would climb out of /repos/{owner}/{repo}.
	for _, part := range strings.SplitN(repo, "/", 2) {
		if part == "." || part == ".." {
			return ErrInvalidRepo
		}
	}
	return nil
}

// ListJobs lists the jobs of a run, including earlier attempts.
func (c *Client) ListJobs(ctx context.Context, repo string, runID int64) ([]Job, error) {
	if err := CheckRepo(repo); err != nil {
		return nil, err
	}
	var all []Job
	for page := 1; page <= maxPages; page++ {
		q := url.Values{"filter": {"all"}, "per_page": {strconv.Itoa(perPage)}, "page": {strconv.Itoa(page)}}
		var out struct {
			Jobs []Job `json:"jobs"`
		}
		if err := c.get(ctx, "/repos/"+repo+"/actions/runs/"+strconv.FormatInt(runID, 10)+"/jobs", q, &out); err != nil {
			return nil, err
		}
		all = append(all, out.Jobs...)
		if len(out.Jobs) < perPage {
			return all, nil
		}
	}
	return nil, ErrTruncated
}

// ListRunsSince lists every run of the repo created at or after since.
func (c *Client) ListRunsSince(ctx context.Context, repo string, since time.Time) ([]Run, error) {
	if err := CheckRepo(repo); err != nil {
		return nil, err
	}
	var all []Run
	for page := 1; page <= maxPages; page++ {
		q := url.Values{
			"created":  {">=" + since.UTC().Format(time.RFC3339)},
			"per_page": {strconv.Itoa(perPage)},
			"page":     {strconv.Itoa(page)},
		}
		var out struct {
			Runs []Run `json:"workflow_runs"`
		}
		if err := c.get(ctx, "/repos/"+repo+"/actions/runs", q, &out); err != nil {
			return nil, err
		}
		all = append(all, out.Runs...)
		if len(out.Runs) < perPage {
			return all, nil
		}
	}
	return nil, ErrTruncated
}

// waitForRateLimit blocks until a previously seen exhausted limit has reset,
// or returns ErrRateLimited if that would take longer than MaxRateWait.
func (c *Client) waitForRateLimit(ctx context.Context) error {
	c.mu.Lock()
	reset := c.resetAt
	c.mu.Unlock()
	if reset.IsZero() {
		return nil
	}
	wait := reset.Sub(c.Now())
	if wait <= 0 {
		c.mu.Lock()
		c.resetAt = time.Time{}
		c.mu.Unlock()
		return nil
	}
	if wait > c.MaxRateWait {
		return ErrRateLimited
	}
	if err := c.Sleep(ctx, wait); err != nil {
		return err
	}
	c.mu.Lock()
	c.resetAt = time.Time{}
	c.mu.Unlock()
	return nil
}

func (c *Client) noteRateLimit(h http.Header) {
	if h.Get("X-RateLimit-Remaining") != "0" {
		return
	}
	secs, err := strconv.ParseInt(h.Get("X-RateLimit-Reset"), 10, 64)
	if err != nil {
		return
	}
	c.mu.Lock()
	c.resetAt = time.Unix(secs, 0)
	c.mu.Unlock()
}

// get sends one GET. It is the only way the client talks to GitHub.
func (c *Client) get(ctx context.Context, path string, query url.Values, out any) error {
	const method = http.MethodGet
	if err := c.waitForRateLimit(ctx); err != nil {
		return err
	}
	u := c.BaseURL + path
	if len(query) > 0 {
		u += "?" + query.Encode()
	}
	req, err := http.NewRequestWithContext(ctx, method, u, nil)
	if err != nil {
		return fmt.Errorf("github %s %s: build request", method, path)
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", apiVersion)

	resp, err := c.http.Do(req)
	if err != nil {
		// Do not wrap err: *url.Error repeats the URL, and we would rather
		// keep every error string free of anything but method, path, cause.
		return fmt.Errorf("github %s %s: %w", method, path, unwrapTransport(err))
	}
	defer resp.Body.Close()
	c.noteRateLimit(resp.Header)

	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<20))
		return &APIError{Method: method, Path: path, Status: resp.StatusCode}
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, maxBody)).Decode(out); err != nil {
		return fmt.Errorf("github %s %s: decode response: %w", method, path, err)
	}
	return nil
}

func unwrapTransport(err error) error {
	var ue *url.Error
	if errors.As(err, &ue) {
		return ue.Err
	}
	return err
}
