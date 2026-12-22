package source

import (
	"testing"

	"github.com/actions/scaleset"
)

// GitHub sends runnerRequestId 0 on JobStarted and JobCompleted (seen on the
// local environment on 2026-12-21), so the job ID is what ties the three
// messages of one job together.
func TestToMessageCarriesTheJobIDOfEveryJobMessage(t *testing.T) {
	base := func(id string) scaleset.JobMessageBase { return scaleset.JobMessageBase{JobID: id} }
	m := toMessage(&scaleset.RunnerScaleSetMessage{
		MessageID:            7,
		JobAssignedMessages:  []*scaleset.JobAssigned{{JobMessageBase: base("a")}},
		JobStartedMessages:   []*scaleset.JobStarted{{RunnerName: "r1", JobMessageBase: base("a")}},
		JobCompletedMessages: []*scaleset.JobCompleted{{RunnerName: "r1", Result: "succeeded", JobMessageBase: base("a")}},
	})
	if m.ID != 7 {
		t.Fatalf("ID = %d, want 7", m.ID)
	}
	if len(m.Assigned) != 1 || m.Assigned[0].JobID != "a" {
		t.Fatalf("Assigned = %+v, want job a", m.Assigned)
	}
	if len(m.Started) != 1 || m.Started[0].JobID != "a" || m.Started[0].RunnerName != "r1" {
		t.Fatalf("Started = %+v, want job a on r1", m.Started)
	}
	if len(m.Completed) != 1 || m.Completed[0].JobID != "a" || m.Completed[0].Result != "succeeded" {
		t.Fatalf("Completed = %+v, want job a succeeded", m.Completed)
	}
}

func TestToMessageKeepsEveryStatistic(t *testing.T) {
	m := toMessage(&scaleset.RunnerScaleSetMessage{
		MessageID: 1,
		Statistics: &scaleset.RunnerScaleSetStatistic{
			TotalAvailableJobs: 1, TotalAcquiredJobs: 2, TotalAssignedJobs: 3, TotalRunningJobs: 4,
			TotalRegisteredRunners: 5, TotalBusyRunners: 6, TotalIdleRunners: 7,
		},
	})
	want := Stats{
		TotalAvailableJobs: 1, TotalAcquiredJobs: 2, TotalAssignedJobs: 3, TotalRunningJobs: 4,
		TotalRegisteredRunners: 5, TotalBusyRunners: 6, TotalIdleRunners: 7,
	}
	if m.Stats == nil || *m.Stats != want {
		t.Fatalf("Stats = %+v, want %+v", m.Stats, want)
	}
}
