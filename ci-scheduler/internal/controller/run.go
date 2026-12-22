package controller

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

// Intervals are how often the loop re-reads the outside world.
type Intervals struct {
	Demand time.Duration // GitHub job queue
	Usage  time.Duration // node usage
}

type pollEvent struct {
	set *setState
	msg *source.Message
	err error
	// ok marks a successful GetMessage that returned no message (msg is nil).
	ok bool
	// fatal means the poller gave up; the listener must exit so Kubernetes
	// restarts it with fresh sessions.
	fatal bool
	// done is closed by the main loop once msg is applied; the poller then
	// deletes the message, so a crash in between redelivers it.
	done chan struct{}
}

// poller long-polls one session. Its capacity can change while a poll is in
// flight; the poll is then cancelled and restarted, otherwise a new grant
// would wait out the server's ~50 second poll timeout.
type poller struct {
	set  *setState
	sess source.Session
	// log prints capacity_sent; the logger is safe for concurrent use.
	log func(event string, attrs ...any)

	mu     sync.Mutex
	cap    int
	cancel context.CancelFunc
	used   int
	// sent is the capacity the last GetMessage carried (0 before the first).
	sent int
}

func (p *poller) setCapacity(n int) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.cap == n {
		return
	}
	p.cap = n
	if p.cancel != nil && p.used != n {
		p.cancel()
	}
}

// begin returns the capacity to poll with and a context that is cancelled if
// the capacity changes before the poll ends. It is called right before
// GetMessage and logs capacity_sent when the capacity differs from the one the
// previous GetMessage carried, so the log holds exactly the values GitHub
// received, without one event per poll.
func (p *poller) begin(parent context.Context) (context.Context, context.CancelFunc, int) {
	ctx, cancel := context.WithCancel(parent)
	p.mu.Lock()
	defer p.mu.Unlock()
	p.cancel, p.used = cancel, p.cap
	if p.cap != p.sent {
		if p.log != nil {
			p.log("capacity_sent", "scale_set", p.set.ss.Name, "from", p.sent, "to", p.cap)
		}
		p.sent = p.cap
	}
	return ctx, cancel, p.cap
}

// Poll retry delays: 5s doubling up to 60s (then jittered) between failures.
const (
	pollRetryBase   = 5 * time.Second
	pollRetryMax    = 60 * time.Second
	maxPollFailures = 6 // consecutive GetMessage errors before giving up
)

func pollBackoff(failures int) time.Duration {
	return min(pollRetryBase<<(failures-1), pollRetryMax)
}

func (p *poller) run(ctx context.Context, events chan<- pollEvent, sleep func(context.Context, time.Duration) error, jitter func(time.Duration) time.Duration) {
	last := 0
	failures := 0
	for ctx.Err() == nil {
		pollCtx, cancel, n := p.begin(ctx)
		msg, err := p.sess.GetMessage(pollCtx, last, n)
		restarted := pollCtx.Err() != nil && ctx.Err() == nil
		cancel()
		if err == nil && !restarted {
			failures = 0
		}
		switch {
		case ctx.Err() != nil:
			return
		case restarted:
			continue
		case err != nil:
			// A session the server dropped never recovers by polling it again.
			failures++
			fatal := failures >= maxPollFailures
			select {
			case events <- pollEvent{set: p.set, err: err, fatal: fatal}:
			case <-ctx.Done():
				return
			}
			if fatal || sleep(ctx, jitter(pollBackoff(failures))) != nil {
				return
			}
			continue
		case msg == nil:
			select {
			case events <- pollEvent{set: p.set, ok: true}:
			case <-ctx.Done():
				return
			}
			continue
		}
		done := make(chan struct{})
		select {
		case events <- pollEvent{set: p.set, msg: msg, done: done}:
		case <-ctx.Done():
			return
		}
		select {
		case <-done:
		case <-ctx.Done():
			return
		}
		if err := p.sess.DeleteMessage(ctx, msg.ID); err != nil && ctx.Err() == nil {
			select {
			case events <- pollEvent{set: p.set, err: err}:
			case <-ctx.Done():
				return
			}
		}
		last = msg.ID
	}
}

// Run sets up, then serves until ctx ends. Sessions are always closed.
func (c *Controller) Run(ctx context.Context, iv Intervals) error {
	defer c.closeSessions()
	if err := c.Setup(ctx); err != nil {
		return err
	}

	pollCtx, stop := context.WithCancel(ctx)
	var wg sync.WaitGroup
	defer func() { stop(); wg.Wait() }()

	events := make(chan pollEvent)
	pollers := make([]*poller, 0, len(c.sets))
	for _, s := range c.sets {
		pollers = append(pollers, &poller{set: s, sess: s.sess, log: c.log})
	}
	push := func() {
		for _, p := range pollers {
			p.setCapacity(c.Capacity(p.set.ss.Name))
		}
	}

	c.RefreshLimit(ctx)
	c.RefreshDemand(ctx)
	c.Settle(ctx)
	push()
	for _, p := range pollers {
		wg.Add(1)
		go func() { defer wg.Done(); p.run(pollCtx, events, c.deps.Sleep, c.deps.Jitter) }()
	}

	demand, usageTick := time.NewTicker(iv.Demand), time.NewTicker(iv.Usage)
	defer demand.Stop()
	defer usageTick.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case ev := <-events:
			if ev.err != nil {
				c.log("poll_failed", "scale_set", ev.set.ss.Name, "error", ev.err.Error(), "fatal", ev.fatal)
				if ev.fatal {
					return fmt.Errorf("scale set %s: %d consecutive poll failures, exiting so the session is reopened: %w",
						ev.set.ss.Name, maxPollFailures, ev.err)
				}
				continue
			}
			c.pollOK(ev.set)
			if ev.msg == nil {
				continue
			}
			c.HandleMessage(ctx, ev.set, ev.msg)
			close(ev.done)
		case <-usageTick.C:
			c.RefreshLimit(ctx)
			c.Settle(ctx)
		case <-demand.C:
			c.checkStartOverdue()
			c.RefreshDemand(ctx)
			c.Settle(ctx)
		}
		push()
	}
}

func (c *Controller) closeSessions() {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	for _, s := range c.sets {
		if s.sess == nil {
			continue
		}
		if err := s.sess.Close(ctx); err != nil && !errors.Is(err, context.Canceled) {
			c.log("session_close_failed", "scale_set", s.ss.Name, "error", err.Error())
		}
	}
}
