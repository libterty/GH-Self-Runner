// Command reconcile is the CronJob entrypoint: one read-only reconcile of the
// real jobs' queue times over every configured repo, then exit. Everything it
// measures goes to stdout as JSON lines for Alloy and Loki. It sends GET
// requests only; it never starts, cancels or deletes anything in a repo.
//
// Configuration is environment only. The PAT is read from a file
// (GITHUB_TOKEN_FILE), never from argv or an environment variable value, so it
// cannot show up in a process listing.
package main

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/event"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/ghrest"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/queuetime"
)

const (
	apiBaseURL = "https://api.github.com"
	// maxRateWait is how long a run will sit out an exhausted rate limit.
	maxRateWait = time.Minute
)

// options are the things tests replace; main uses the zero value.
type options struct {
	BaseURL string
	HTTP    *http.Client
	Now     func() time.Time
	Sleep   func(ctx context.Context, d time.Duration) error
}

type config struct {
	token          string
	repos          []string
	lookback       time.Duration
	period         time.Duration
	scaleSetPrefix string
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	os.Exit(run(ctx, os.Getenv, os.Stdout, os.Stderr, options{}))
}

func run(ctx context.Context, getenv func(string) string, stdout, stderr io.Writer, opts options) int {
	cfg, err := loadConfig(getenv)
	if err != nil {
		// Config errors never include the token: it is not part of any message.
		fmt.Fprintln(stderr, "reconcile: configuration error:", err)
		return 2
	}
	if opts.BaseURL == "" {
		opts.BaseURL = apiBaseURL
	}
	if opts.Now == nil {
		opts.Now = time.Now
	}
	if opts.Sleep == nil {
		opts.Sleep = ghrest.SleepCtx
	}

	client := ghrest.New(opts.BaseURL, cfg.token, opts.HTTP)
	client.Now, client.Sleep, client.MaxRateWait = opts.Now, opts.Sleep, maxRateWait
	emit := event.New(stdout, opts.Now, cfg.token)

	// Report jobs that started in the last whole period before this run began.
	// The window sits on clock boundaries, not on this process's start time, so
	// consecutive runs tile the timeline however late each one started.
	w := reconcileWindow(opts.Now(), cfg.period, cfg.lookback)
	(&queuetime.Reconciler{API: client, Repos: cfg.repos, ScaleSetPrefix: cfg.scaleSetPrefix, Emit: emit, Now: opts.Now}).Reconcile(ctx, w)
	return 0
}

// reconcileWindow returns [floor(start, period) - period, floor(start, period)).
// Because the boundaries come from the clock and not from start, two runs whose
// start times differ by any jitter below one period cover adjacent windows:
// no job falls between them and none is in both. The period must equal the
// CronJob's interval, otherwise the windows are still disjoint but leave gaps
// or lag. Since is lookback before the aligned boundary, not before start, so
// it never falls inside the window: loadConfig keeps lookback >= period, and a
// start-based Since with the shortest lookback would drop runs created between
// From and start from both cycles.
func reconcileWindow(start time.Time, period, lookback time.Duration) queuetime.Window {
	to := start.Truncate(period)
	return queuetime.Window{Since: to.Add(-lookback), From: to.Add(-period), To: to}
}

func loadConfig(getenv func(string) string) (config, error) {
	var c config

	path := getenv("GITHUB_TOKEN_FILE")
	if path == "" {
		return c, fmt.Errorf("GITHUB_TOKEN_FILE is required")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return c, fmt.Errorf("cannot read GITHUB_TOKEN_FILE")
	}
	c.token = strings.TrimSpace(string(raw))
	if c.token == "" {
		return c, fmt.Errorf("GITHUB_TOKEN_FILE is empty")
	}

	// The error text never repeats the value: a wrong variable could hold a token.
	if c.repos, err = parseRepos(getenv("RECONCILE_REPOS")); err != nil {
		return c, fmt.Errorf("RECONCILE_REPOS: %w (want owner/repo,...)", err)
	}

	for _, d := range []struct {
		name string
		def  time.Duration
		dst  *time.Duration
	}{
		{"RECONCILE_LOOKBACK", 6 * time.Hour, &c.lookback},
		{"RECONCILE_PERIOD", 5 * time.Minute, &c.period},
	} {
		*d.dst = d.def
		if v := getenv(d.name); v != "" {
			parsed, err := time.ParseDuration(v)
			if err != nil || parsed <= 0 {
				return c, fmt.Errorf("%s: want a positive duration such as 5m", d.name)
			}
			*d.dst = parsed
		}
	}
	c.scaleSetPrefix = getenv("RECONCILE_SCALE_SET_PREFIX")
	if c.lookback < c.period {
		return c, fmt.Errorf("RECONCILE_LOOKBACK must not be shorter than RECONCILE_PERIOD")
	}
	return c, nil
}

// parseRepos splits a comma list of plain owner/repo. An "@ref" suffix is
// rejected along with anything else that is not owner/repo: the reconcile has
// no ref to use.
func parseRepos(s string) ([]string, error) {
	var repos []string
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		if err := ghrest.CheckRepo(part); err != nil {
			return nil, fmt.Errorf("an entry is not a plain owner/repo")
		}
		repos = append(repos, part)
	}
	if len(repos) == 0 {
		return nil, fmt.Errorf("no repos configured")
	}
	return repos, nil
}
