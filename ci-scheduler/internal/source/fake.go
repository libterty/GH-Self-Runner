package source

import (
	"context"
	"fmt"
	"sync"
)

// Fake is an in-memory Source for tests. All methods are safe for concurrent
// use. Configure it through the exported fields before use, or the setters.
type Fake struct {
	mu sync.Mutex

	// SessionErrs are returned by OpenSession one per call, in order, before it succeeds.
	SessionErrs []error
	// JIT is returned by GenerateJIT; JITErr fails it.
	JIT    string
	JITErr error
	// QueueErr fails ListQueuedJobs.
	QueueErr error

	getErrs map[int]error // by scale set ID: fails every GetMessage of its sessions

	// PerRepoIDs numbers scale sets per repo, as GitHub does for repo-level
	// scale sets: the first scale set of every repo gets ID 1. The ID-keyed
	// helpers (Session, SetInitial, SetGetErr) are ambiguous in this mode.
	PerRepoIDs bool
	repoIDs    map[string]int

	nextID   int
	sets     map[string]ScaleSet
	queued   map[string][]QueuedJob
	initial  map[int]Stats
	sessions map[int]*FakeSession

	// Records.
	Opens       int
	JITNames    []string
	CreatedSets []string
}

func NewFake() *Fake {
	return &Fake{
		JIT:      "FAKE-JIT-CONFIG",
		sets:     map[string]ScaleSet{},
		queued:   map[string][]QueuedJob{},
		initial:  map[int]Stats{},
		sessions: map[int]*FakeSession{},
	}
}

func (f *Fake) SetQueued(repo string, jobs []QueuedJob) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.queued[repo] = jobs
}

// SetGetErr makes every GetMessage on the scale set's sessions fail with err.
func (f *Fake) SetGetErr(scaleSetID int, err error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.getErrs == nil {
		f.getErrs = map[int]error{}
	}
	f.getErrs[scaleSetID] = err
}

func (f *Fake) SetInitial(scaleSetID int, st Stats) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.initial[scaleSetID] = st
}

// Session returns the most recently opened session of a scale set, or nil.
func (f *Fake) Session(scaleSetID int) *FakeSession {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.sessions[scaleSetID]
}

func (f *Fake) EnsureScaleSet(_ context.Context, repo, name string) (ScaleSet, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if ss, ok := f.sets[name]; ok {
		return ss, nil
	}
	id := 0
	if f.PerRepoIDs {
		if f.repoIDs == nil {
			f.repoIDs = map[string]int{}
		}
		f.repoIDs[repo]++
		id = f.repoIDs[repo]
	} else {
		f.nextID++
		id = f.nextID
	}
	ss := ScaleSet{ID: id, Repo: repo, Name: name}
	f.sets[name] = ss
	f.CreatedSets = append(f.CreatedSets, name)
	return ss, nil
}

func (f *Fake) OpenSession(_ context.Context, ss ScaleSet, _ string) (Session, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.Opens++
	if len(f.SessionErrs) > 0 {
		err := f.SessionErrs[0]
		f.SessionErrs = f.SessionErrs[1:]
		return nil, err
	}
	s := &FakeSession{initial: f.initial[ss.ID], msgs: make(chan *Message, 16), getErr: f.getErrs[ss.ID]}
	f.sessions[ss.ID] = s
	return s, nil
}

func (f *Fake) GenerateJIT(_ context.Context, _ ScaleSet, runnerName string) (string, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.JITNames = append(f.JITNames, runnerName)
	if f.JITErr != nil {
		return "", f.JITErr
	}
	return f.JIT, nil
}

func (f *Fake) ListQueuedJobs(_ context.Context, repo string) ([]QueuedJob, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.QueueErr != nil {
		return nil, f.QueueErr
	}
	return append([]QueuedJob(nil), f.queued[repo]...), nil
}

// FakeSession is a Session whose messages the test pushes.
type FakeSession struct {
	mu       sync.Mutex
	initial  Stats
	msgs     chan *Message
	closed   bool
	capCalls []int
	deleted  []int
	getErr   error
}

// Push queues a message for the next GetMessage.
func (s *FakeSession) Push(m *Message) { s.msgs <- m }

// Capacities returns the maxCapacity of every GetMessage call so far.
func (s *FakeSession) Capacities() []int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]int(nil), s.capCalls...)
}

func (s *FakeSession) Closed() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.closed
}

func (s *FakeSession) Deleted() []int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]int(nil), s.deleted...)
}

func (s *FakeSession) Initial() Stats { return s.initial }

func (s *FakeSession) GetMessage(ctx context.Context, _ int, maxCapacity int) (*Message, error) {
	s.mu.Lock()
	s.capCalls = append(s.capCalls, maxCapacity)
	err := s.getErr
	s.mu.Unlock()
	if err != nil {
		return nil, err
	}
	select {
	case m := <-s.msgs:
		return m, nil
	case <-ctx.Done():
		return nil, fmt.Errorf("get message: %w", ctx.Err())
	}
}

func (s *FakeSession) DeleteMessage(_ context.Context, id int) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.deleted = append(s.deleted, id)
	return nil
}

func (s *FakeSession) Close(context.Context) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.closed = true
	return nil
}
