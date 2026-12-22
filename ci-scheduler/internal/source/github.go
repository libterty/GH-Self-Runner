package source

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"

	"github.com/actions/scaleset"
)

const (
	runnerGroupID = 1
	userAgent     = "gh-self-runner-listener"
)

// GitHub implements Source with actions/scaleset for scale sets and sessions
// and the REST API for the job queue.
type GitHub struct {
	token   string
	baseURL string // https://github.com
	rest    *restClient

	mu      sync.Mutex
	clients map[string]*scaleset.Client // by repo
}

// NewGitHub returns a Source for repos under baseURL (https://github.com).
// apiURL is the REST endpoint (https://api.github.com).
func NewGitHub(token, baseURL, apiURL string) *GitHub {
	return &GitHub{
		token:   token,
		baseURL: strings.TrimRight(baseURL, "/"),
		rest:    newRESTClient(token, apiURL),
		clients: make(map[string]*scaleset.Client),
	}
}

func (g *GitHub) client(repo string) (*scaleset.Client, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if c, ok := g.clients[repo]; ok {
		return c, nil
	}
	c, err := scaleset.NewClientWithPersonalAccessToken(scaleset.NewClientWithPersonalAccessTokenConfig{
		GitHubConfigURL:     g.baseURL + "/" + repo,
		PersonalAccessToken: g.token,
		SystemInfo:          scaleset.SystemInfo{System: userAgent, Version: "1"},
	})
	if err != nil {
		return nil, fmt.Errorf("scaleset client for %s: %w", repo, err)
	}
	g.clients[repo] = c
	return c, nil
}

func (g *GitHub) EnsureScaleSet(ctx context.Context, repo, name string) (ScaleSet, error) {
	c, err := g.client(repo)
	if err != nil {
		return ScaleSet{}, err
	}
	ss, err := c.GetRunnerScaleSet(ctx, runnerGroupID, name)
	if err != nil {
		return ScaleSet{}, fmt.Errorf("get scale set %s: %w", name, err)
	}
	if ss == nil {
		ss, err = c.CreateRunnerScaleSet(ctx, &scaleset.RunnerScaleSet{
			Name:          name,
			RunnerGroupID: runnerGroupID,
			Labels:        []scaleset.Label{{Name: name, Type: "System"}},
			RunnerSetting: scaleset.RunnerSetting{DisableUpdate: true},
		})
		if err != nil {
			return ScaleSet{}, fmt.Errorf("create scale set %s: %w", name, err)
		}
	}
	return ScaleSet{ID: ss.ID, Repo: repo, Name: name}, nil
}

func (g *GitHub) OpenSession(ctx context.Context, ss ScaleSet, owner string) (Session, error) {
	c, err := g.client(ss.Repo)
	if err != nil {
		return nil, err
	}
	s, err := c.MessageSessionClient(ctx, ss.ID, owner)
	if err != nil {
		return nil, mapSessionError(err)
	}
	return &session{s: s}, nil
}

func (g *GitHub) GenerateJIT(ctx context.Context, ss ScaleSet, runnerName string) (string, error) {
	c, err := g.client(ss.Repo)
	if err != nil {
		return "", err
	}
	cfg, err := c.GenerateJitRunnerConfig(ctx, &scaleset.RunnerScaleSetJitRunnerSetting{Name: runnerName}, ss.ID)
	if err != nil {
		return "", fmt.Errorf("generate jit config for %s: %w", runnerName, err)
	}
	return cfg.EncodedJITConfig, nil
}

func (g *GitHub) ListQueuedJobs(ctx context.Context, repo string) ([]QueuedJob, error) {
	return g.rest.queuedJobs(ctx, repo)
}

// mapSessionError turns GitHub's 409 into ErrSessionConflict.
func mapSessionError(err error) error {
	if errors.Is(err, scaleset.ConflictError) {
		return fmt.Errorf("%w: %w", ErrSessionConflict, err)
	}
	return fmt.Errorf("open session: %w", err)
}

type session struct {
	s *scaleset.MessageSessionClient
}

func (s *session) Initial() Stats {
	return toStats(s.s.Session().Statistics)
}

func (s *session) GetMessage(ctx context.Context, lastID, maxCapacity int) (*Message, error) {
	m, err := s.s.GetMessage(ctx, lastID, maxCapacity)
	if err != nil || m == nil {
		return nil, err
	}
	return toMessage(m), nil
}

// toMessage keeps the parts of a scale set message the listener uses.
func toMessage(m *scaleset.RunnerScaleSetMessage) *Message {
	out := &Message{ID: m.MessageID}
	if m.Statistics != nil {
		st := toStats(m.Statistics)
		out.Stats = &st
	}
	for _, j := range m.JobAssignedMessages {
		out.Assigned = append(out.Assigned, RunnerJob{JobID: j.JobID})
	}
	for _, j := range m.JobStartedMessages {
		out.Started = append(out.Started, RunnerJob{JobID: j.JobID, RunnerName: j.RunnerName})
	}
	for _, j := range m.JobCompletedMessages {
		out.Completed = append(out.Completed, RunnerJob{JobID: j.JobID, RunnerName: j.RunnerName, Result: j.Result})
	}
	return out
}

func (s *session) DeleteMessage(ctx context.Context, id int) error {
	return s.s.DeleteMessage(ctx, id)
}

func (s *session) Close(ctx context.Context) error { return s.s.Close(ctx) }

func toStats(st *scaleset.RunnerScaleSetStatistic) Stats {
	if st == nil {
		return Stats{}
	}
	// Same fields in the same order: a field added upstream breaks the build
	// here instead of being dropped silently.
	return Stats(*st)
}
