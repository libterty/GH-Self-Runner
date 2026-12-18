// Command probe is the CronJob entrypoint: one probe round over every
// configured repo, then one reconcile of real job queue times, then exit.
// Everything it measures goes to stdout as JSON lines for Alloy and Loki.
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
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/probe"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/queuetime"
)

const (
	apiBaseURL = "https://api.github.com"
	// maxRateWait is how long a round will sit out an exhausted rate limit.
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
	token        string
	targets      []probe.Target
	timeout      time.Duration
	pollInterval time.Duration
	lookback     time.Duration
	period       time.Duration
	// skipWindow: a repo with a real job on the pool this recent is covered
	// and not probed; 0 turns this off.
	skipWindow     time.Duration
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
		fmt.Fprintln(stderr, "probe: configuration error:", err)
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

	start := opts.Now()
	(&probe.Prober{
		API: client, Emit: emit, Targets: cfg.targets,
		Timeout: cfg.timeout, PollInterval: cfg.pollInterval,
		Now: opts.Now, Sleep: opts.Sleep,
		SkipWindow: cfg.skipWindow, Lookback: cfg.lookback, ScaleSetPrefix: cfg.scaleSetPrefix,
		DeleteSucceeded: true,
	}).Run(ctx)

	repos := make([]string, len(cfg.targets))
	for i, t := range cfg.targets {
		repos[i] = t.Repo
	}
	// Report jobs that started in the last whole period before this run began.
	// The window sits on clock boundaries, not on this process's start time, so
	// consecutive runs tile the timeline however late each one started.
	w := reconcileWindow(start, cfg.period, cfg.lookback)
	(&queuetime.Reconciler{API: client, Repos: repos, ScaleSetPrefix: cfg.scaleSetPrefix, Emit: emit, Now: opts.Now}).Reconcile(ctx, w)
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

	defRef := getenv("PROBE_DEFAULT_REF")
	if defRef == "" {
		defRef = "main"
	}
	if c.targets, err = probe.ParseTargets(getenv("PROBE_REPOS"), defRef); err != nil {
		return c, fmt.Errorf("PROBE_REPOS: invalid (want owner/repo[@ref],...)")
	}

	for _, d := range []struct {
		name string
		def  time.Duration
		dst  *time.Duration
	}{
		{"PROBE_TIMEOUT", 15 * time.Minute, &c.timeout},
		{"PROBE_POLL_INTERVAL", 15 * time.Second, &c.pollInterval},
		{"RECONCILE_LOOKBACK", 6 * time.Hour, &c.lookback},
		{"RECONCILE_PERIOD", 5 * time.Minute, &c.period},
	} {
		*d.dst = d.def
		if v := getenv(d.name); v != "" {
			parsed, err := time.ParseDuration(v)
			if err != nil || parsed <= 0 {
				return c, fmt.Errorf("%s: want a positive duration such as 15m", d.name)
			}
			*d.dst = parsed
		}
	}
	c.skipWindow = 10 * time.Minute
	if v := getenv("PROBE_SKIP_WINDOW"); v != "" {
		parsed, err := time.ParseDuration(v)
		if err != nil || parsed < 0 {
			return c, fmt.Errorf("PROBE_SKIP_WINDOW: want a duration such as 10m, or 0 to probe every round")
		}
		c.skipWindow = parsed
	}
	c.scaleSetPrefix = getenv("PROBE_SCALE_SET_PREFIX")
	if c.lookback < c.period {
		return c, fmt.Errorf("RECONCILE_LOOKBACK must not be shorter than RECONCILE_PERIOD")
	}
	return c, nil
}
