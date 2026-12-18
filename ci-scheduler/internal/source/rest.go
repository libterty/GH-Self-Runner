package source

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	perPage    = 100
	maxPages   = 5
	maxBody    = 8 << 20
	apiVersion = "2022-11-28"

	// lowWater is the remaining quota below which polling stops until the
	// window resets. The token is shared with a person, who must keep some.
	lowWater = 100
	// defaultPause is how long to wait when GitHub limits us (429, or a 403
	// that says so) without telling when to come back.
	defaultPause = time.Minute
	// maxPause bounds any pause GitHub asks for.
	maxPause = time.Hour
)

// restClient reads the Actions job queue. It needs a token with Actions read
// permission on the repo. The API quota belongs to the token, so the pause
// and the ETag cache are shared by every repo.
type restClient struct {
	token   string
	baseURL string
	http    *http.Client
	now     func() time.Time

	mu          sync.Mutex
	pausedUntil time.Time
	cache       map[string]cached // by request path and query
}

// cached is the last 200 response of a path. A 304 for it costs no quota.
type cached struct {
	etag string
	body []byte
}

// statusError is a non-200 answer that is not a rate limit.
type statusError struct {
	path string
	code int
}

func (e *statusError) Error() string { return fmt.Sprintf("github GET %s: status %d", e.path, e.code) }

func newRESTClient(token, baseURL string) *restClient {
	return &restClient{
		token:   token,
		baseURL: strings.TrimRight(baseURL, "/"),
		http:    &http.Client{Timeout: 30 * time.Second},
		now:     time.Now,
		cache:   map[string]cached{},
	}
}

type runsResponse struct {
	WorkflowRuns []struct {
		ID int64 `json:"id"`
	} `json:"workflow_runs"`
}

type jobsResponse struct {
	Jobs []struct {
		ID        int64     `json:"id"`
		RunID     int64     `json:"run_id"`
		Status    string    `json:"status"`
		Labels    []string  `json:"labels"`
		CreatedAt time.Time `json:"created_at"`
	} `json:"jobs"`
}

// queuedJobs returns every job of the repo whose status is queued. A run is
// "queued" or "in_progress" while one of its jobs waits, so both are listed.
//
// While the quota is exhausted it returns ErrRateLimited without a request. A
// poll that has started always finishes, so low quota never leaves a partial
// answer.
func (c *restClient) queuedJobs(ctx context.Context, repo string) ([]QueuedJob, error) {
	owner, name, ok := strings.Cut(repo, "/")
	if !ok || owner == "" || name == "" {
		return nil, fmt.Errorf("repo %q is not owner/name", repo)
	}
	if err := c.checkPause(); err != nil {
		return nil, err
	}
	base := "/repos/" + url.PathEscape(owner) + "/" + url.PathEscape(name) + "/actions"
	used := map[string]cached{}

	seen := make(map[int64]bool)
	var runIDs []int64
	for _, status := range []string{"queued", "in_progress"} {
		for page := 1; page <= maxPages; page++ {
			var rr runsResponse
			q := fmt.Sprintf("?status=%s&per_page=%d&page=%d", status, perPage, page)
			if err := c.get(ctx, base+"/runs"+q, &rr, used); err != nil {
				return nil, err
			}
			for _, r := range rr.WorkflowRuns {
				if !seen[r.ID] {
					seen[r.ID] = true
					runIDs = append(runIDs, r.ID)
				}
			}
			if len(rr.WorkflowRuns) < perPage {
				break
			}
		}
	}

	var out []QueuedJob
runs:
	for _, id := range runIDs {
		for page := 1; page <= maxPages; page++ {
			var jr jobsResponse
			q := fmt.Sprintf("?filter=latest&per_page=%d&page=%d", perPage, page)
			err := c.get(ctx, fmt.Sprintf("%s/runs/%d/jobs%s", base, id, q), &jr, used)
			var se *statusError
			if errors.As(err, &se) && se.code == http.StatusNotFound {
				continue runs // the run vanished after it was listed; the others still count
			}
			if err != nil {
				return nil, err
			}
			for _, j := range jr.Jobs {
				if j.Status == "queued" {
					out = append(out, QueuedJob{Repo: repo, JobID: j.ID, RunID: j.RunID, Labels: j.Labels, CreatedAt: j.CreatedAt})
				}
			}
			if len(jr.Jobs) < perPage {
				break
			}
		}
	}
	c.keepOnly(base, used)
	return out, nil
}

func (c *restClient) checkPause() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if now := c.now(); now.Before(c.pausedUntil) {
		return fmt.Errorf("%w until %s", ErrRateLimited, c.pausedUntil.UTC().Format(time.RFC3339))
	}
	return nil
}

// keepOnly drops the cached responses of this repo that the finished poll did
// not use (runs that ended), so the cache does not grow with every run.
func (c *restClient) keepOnly(base string, used map[string]cached) {
	c.mu.Lock()
	defer c.mu.Unlock()
	for k := range c.cache {
		if strings.HasPrefix(k, base+"/") {
			if _, ok := used[k]; !ok {
				delete(c.cache, k)
			}
		}
	}
}

// get fetches path into `into`, revalidating with the cached ETag. Every
// response used is recorded in used.
func (c *restClient) get(ctx context.Context, path string, into any, used map[string]cached) error {
	shown := strings.SplitN(path, "?", 2)[0]
	c.mu.Lock()
	prev, hasPrev := c.cache[path]
	c.mu.Unlock()

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+path, nil)
	if err != nil {
		return fmt.Errorf("build request: %w", err)
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", apiVersion)
	req.Header.Set("User-Agent", userAgent)
	if hasPrev {
		req.Header.Set("If-None-Match", prev.etag)
	}
	resp, err := c.http.Do(req)
	if err != nil {
		// url.Error never carries request headers, so the token stays out.
		return fmt.Errorf("github GET %s: %w", shown, err)
	}
	defer resp.Body.Close()

	limited := c.observe(resp)
	switch {
	case limited:
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, maxBody))
		return fmt.Errorf("%w: GET %s: status %d", ErrRateLimited, shown, resp.StatusCode)
	case resp.StatusCode == http.StatusNotModified && hasPrev:
		used[path] = prev
		if err := json.Unmarshal(prev.body, into); err != nil {
			return fmt.Errorf("github GET %s: decode: %w", shown, err)
		}
		return nil
	case resp.StatusCode != http.StatusOK:
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, maxBody))
		return &statusError{path: shown, code: resp.StatusCode}
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, maxBody))
	if err != nil {
		return fmt.Errorf("github GET %s: read: %w", shown, err)
	}
	if err := json.Unmarshal(body, into); err != nil {
		return fmt.Errorf("github GET %s: decode: %w", shown, err)
	}
	entry := cached{etag: resp.Header.Get("ETag"), body: body}
	used[path] = entry
	if entry.etag != "" {
		c.mu.Lock()
		c.cache[path] = entry
		c.mu.Unlock()
	}
	return nil
}

// observe reads the quota headers of a response, pauses polling when the quota
// is nearly gone, and reports whether GitHub is limiting this request. A 403
// without a rate limit signal is a permission problem, not a limit.
func (c *restClient) observe(resp *http.Response) (limited bool) {
	h := resp.Header
	now := c.now()
	remaining, hasRemaining := headerInt(h, "X-RateLimit-Remaining")
	var until time.Time
	if reset, ok := headerInt(h, "X-RateLimit-Reset"); ok {
		until = time.Unix(int64(reset), 0)
	}
	retryAfter, hasRetryAfter := headerInt(h, "Retry-After")

	limited = resp.StatusCode == http.StatusTooManyRequests ||
		(resp.StatusCode == http.StatusForbidden && (hasRetryAfter || (hasRemaining && remaining == 0)))

	var pause time.Time
	switch {
	case hasRetryAfter:
		pause = now.Add(time.Duration(retryAfter) * time.Second)
	case (limited || (hasRemaining && remaining < lowWater)) && until.After(now):
		pause = until
	case limited:
		pause = now.Add(defaultPause)
	}
	if pause.After(now.Add(maxPause)) {
		pause = now.Add(maxPause)
	}
	if pause.After(now) {
		c.mu.Lock()
		if pause.After(c.pausedUntil) {
			c.pausedUntil = pause
		}
		c.mu.Unlock()
	}
	return limited
}

func headerInt(h http.Header, key string) (int, bool) {
	v := h.Get(key)
	if v == "" {
		return 0, false
	}
	n, err := strconv.Atoi(v)
	return n, err == nil && n >= 0
}
