// Package ghrest is the smallest GitHub REST client the probe and the queue
// time reconciler need. It is deliberately not a general client: the only
// workflow it will dispatch is the probe workflow, and that is enforced here,
// before any request leaves the process, because the PAT behind it could
// trigger any workflow (including release.yml) in the repo.
package ghrest

import (
	"bytes"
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

// ProbeWorkflowFile is the only workflow file Dispatch will trigger. It is a
// constant on purpose: it must not come from configuration or arguments.
const ProbeWorkflowFile = "ci-probe.yml"

// ProbeWorkflowPath is the path GitHub reports for runs of ProbeWorkflowFile.
const ProbeWorkflowPath = ".github/workflows/" + ProbeWorkflowFile

const (
	apiVersion = "2022-11-28"
	perPage    = 100
	maxPages   = 10
	// maxBody bounds how much of a response we are willing to decode.
	maxBody = 16 << 20
)

var (
	// ErrWorkflowNotAllowed is returned when Dispatch is asked for any file
	// other than ProbeWorkflowFile. No request is sent.
	ErrWorkflowNotAllowed = errors.New("ghrest: only the probe workflow may be dispatched")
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

// IsProbe reports a run of the probe workflow, whoever dispatched it. GitHub
// may append "@ref" to the path.
func (r Run) IsProbe() bool {
	path, _, _ := strings.Cut(r.Path, "@")
	return path == ProbeWorkflowPath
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

func checkRepo(repo string) error {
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

// Dispatch triggers a workflow_dispatch. workflowFile must be ProbeWorkflowFile.
func (c *Client) Dispatch(ctx context.Context, repo, workflowFile, ref string, inputs map[string]string) error {
	if workflowFile != ProbeWorkflowFile {
		return ErrWorkflowNotAllowed
	}
	if err := checkRepo(repo); err != nil {
		return err
	}
	body, err := json.Marshal(map[string]any{"ref": ref, "inputs": inputs})
	if err != nil {
		return err
	}
	return c.do(ctx, http.MethodPost, "/repos/"+repo+"/actions/workflows/"+ProbeWorkflowFile+"/dispatches", nil, body, nil)
}

// ListProbeRuns lists the newest workflow_dispatch runs of the probe workflow.
func (c *Client) ListProbeRuns(ctx context.Context, repo string) ([]Run, error) {
	if err := checkRepo(repo); err != nil {
		return nil, err
	}
	q := url.Values{"event": {"workflow_dispatch"}, "per_page": {"30"}}
	var out struct {
		Runs []Run `json:"workflow_runs"`
	}
	if err := c.do(ctx, http.MethodGet, "/repos/"+repo+"/actions/workflows/"+ProbeWorkflowFile+"/runs", q, nil, &out); err != nil {
		return nil, err
	}
	return out.Runs, nil
}

// GetRun fetches one run.
func (c *Client) GetRun(ctx context.Context, repo string, id int64) (Run, error) {
	var run Run
	if err := checkRepo(repo); err != nil {
		return run, err
	}
	err := c.do(ctx, http.MethodGet, "/repos/"+repo+"/actions/runs/"+strconv.FormatInt(id, 10), nil, nil, &run)
	return run, err
}

// ListJobs lists the jobs of a run, including earlier attempts.
func (c *Client) ListJobs(ctx context.Context, repo string, runID int64) ([]Job, error) {
	if err := checkRepo(repo); err != nil {
		return nil, err
	}
	var all []Job
	for page := 1; page <= maxPages; page++ {
		q := url.Values{"filter": {"all"}, "per_page": {strconv.Itoa(perPage)}, "page": {strconv.Itoa(page)}}
		var out struct {
			Jobs []Job `json:"jobs"`
		}
		if err := c.do(ctx, http.MethodGet, "/repos/"+repo+"/actions/runs/"+strconv.FormatInt(runID, 10)+"/jobs", q, nil, &out); err != nil {
			return nil, err
		}
		all = append(all, out.Jobs...)
		if len(out.Jobs) < perPage {
			return all, nil
		}
	}
	return nil, ErrTruncated
}

// CancelRun asks GitHub to cancel a run. It cannot tell whose run it is:
// callers must have matched the run to their own probe ID first.
func (c *Client) CancelRun(ctx context.Context, repo string, id int64) error {
	if err := checkRepo(repo); err != nil {
		return err
	}
	return c.do(ctx, http.MethodPost, "/repos/"+repo+"/actions/runs/"+strconv.FormatInt(id, 10)+"/cancel", nil, nil, nil)
}

// DeleteRun deletes a run. It cannot tell whose run it is: callers must have
// matched the run to their own probe ID first.
func (c *Client) DeleteRun(ctx context.Context, repo string, id int64) error {
	if err := checkRepo(repo); err != nil {
		return err
	}
	return c.do(ctx, http.MethodDelete, "/repos/"+repo+"/actions/runs/"+strconv.FormatInt(id, 10), nil, nil, nil)
}

// ListRunsSince lists every run of the repo created at or after since.
func (c *Client) ListRunsSince(ctx context.Context, repo string, since time.Time) ([]Run, error) {
	if err := checkRepo(repo); err != nil {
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
		if err := c.do(ctx, http.MethodGet, "/repos/"+repo+"/actions/runs", q, nil, &out); err != nil {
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

func (c *Client) do(ctx context.Context, method, path string, query url.Values, body []byte, out any) error {
	if err := c.waitForRateLimit(ctx); err != nil {
		return err
	}
	u := c.BaseURL + path
	if len(query) > 0 {
		u += "?" + query.Encode()
	}
	var rd io.Reader
	if body != nil {
		rd = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, u, rd)
	if err != nil {
		return fmt.Errorf("github %s %s: build request", method, path)
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", apiVersion)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}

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
	if out == nil {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<20))
		return nil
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
