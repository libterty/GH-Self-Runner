package kube

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
)

const testNS = "ci-runners"

func newFake(t *testing.T) (*fake.Clientset, PodClient) {
	t.Helper()
	cs := fake.NewClientset()
	// The real API server assigns UIDs; the fake does not.
	cs.PrependReactor("create", "pods", func(a k8stesting.Action) (bool, runtime.Object, error) {
		pod := a.(k8stesting.CreateAction).GetObject().(*corev1.Pod)
		pod.UID = types.UID("uid-" + pod.Name)
		return false, nil, nil
	})
	return cs, NewPodClient(cs, testNS)
}

func countObjects(t *testing.T, cs *fake.Clientset) (pods, secrets int) {
	t.Helper()
	p, _ := cs.CoreV1().Pods(testNS).List(context.Background(), metav1.ListOptions{})
	s, _ := cs.CoreV1().Secrets(testNS).List(context.Background(), metav1.ListOptions{})
	return len(p.Items), len(s.Items)
}

func TestCreateRunnerCreatesPodAndOwnedSecret(t *testing.T) {
	cs, c := newFake(t)
	if err := c.CreateRunner(context.Background(), baseParams()); err != nil {
		t.Fatal(err)
	}
	pod, err := cs.CoreV1().Pods(testNS).Get(context.Background(), "runner-abc12", metav1.GetOptions{})
	if err != nil {
		t.Fatal(err)
	}
	secret, err := cs.CoreV1().Secrets(testNS).Get(context.Background(), "jit-runner-abc12", metav1.GetOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if len(secret.OwnerReferences) != 1 || secret.OwnerReferences[0].UID != pod.UID || pod.UID == "" {
		t.Errorf("ownerReferences = %v, pod uid %q", secret.OwnerReferences, pod.UID)
	}
}

func TestCreateRunnerSecretFailureDeletesPod(t *testing.T) {
	cs, c := newFake(t)
	cs.PrependReactor("create", "secrets", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, fmt.Errorf("boom while handling %s", testJIT)
	})
	err := c.CreateRunner(context.Background(), baseParams())
	if err == nil {
		t.Fatal("want error")
	}
	if strings.Contains(err.Error(), testJIT) {
		t.Errorf("error leaks the JIT config: %v", err)
	}
	if pods, secrets := countObjects(t, cs); pods != 0 || secrets != 0 {
		t.Errorf("leftovers: %d pods, %d secrets", pods, secrets)
	}
}

func TestCreateRunnerCleansUpEvenWhenContextCancelled(t *testing.T) {
	cs, c := newFake(t)
	ctx, cancel := context.WithCancel(context.Background())
	cs.PrependReactor("create", "secrets", func(k8stesting.Action) (bool, runtime.Object, error) {
		cancel()
		return true, nil, errors.New("interrupted")
	})
	if err := c.CreateRunner(ctx, baseParams()); err == nil {
		t.Fatal("want error")
	}
	if pods, _ := countObjects(t, cs); pods != 0 {
		t.Errorf("pod left behind after cancel")
	}
}

func quotaErr() error {
	return apierrors.NewForbidden(schema.GroupResource{Resource: "pods"}, "runner-abc12",
		errors.New("exceeded quota: ci-runners, requested: limits.cpu=2, used: limits.cpu=10, limited: limits.cpu=10500m"))
}

func TestCreateRunnerQuotaRejected(t *testing.T) {
	cs, c := newFake(t)
	cs.PrependReactor("create", "pods", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, quotaErr()
	})
	err := c.CreateRunner(context.Background(), baseParams())
	if !IsQuotaRejected(err) {
		t.Fatalf("IsQuotaRejected(%v) = false", err)
	}
	if pods, secrets := countObjects(t, cs); pods != 0 || secrets != 0 {
		t.Errorf("leftovers: %d pods, %d secrets", pods, secrets)
	}
}

func TestIsQuotaRejected(t *testing.T) {
	forbiddenOther := apierrors.NewForbidden(schema.GroupResource{Resource: "pods"}, "x", errors.New("violates PodSecurity"))
	notForbidden := apierrors.NewBadRequest("exceeded quota")
	cases := map[string]struct {
		err  error
		want bool
	}{
		"quota":         {quotaErr(), true},
		"wrapped quota": {fmt.Errorf("create: %w", quotaErr()), true},
		"other 403":     {forbiddenOther, false},
		"not 403":       {notForbidden, false},
		"plain":         {errors.New("exceeded quota"), false},
		"nil":           {nil, false},
	}
	for name, c := range cases {
		if got := IsQuotaRejected(c.err); got != c.want {
			t.Errorf("%s: got %v, want %v", name, got, c.want)
		}
	}
}

func TestListRunnerPodsUsesComponentSelector(t *testing.T) {
	cs, c := newFake(t)
	mk := func(name, component string) *corev1.Pod {
		return &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: testNS,
			Labels: map[string]string{"app.kubernetes.io/component": component}}}
	}
	for _, p := range []*corev1.Pod{mk("r1", "runner"), mk("l1", "listener"), mk("r2", "runner")} {
		if _, err := cs.CoreV1().Pods(testNS).Create(context.Background(), p, metav1.CreateOptions{}); err != nil {
			t.Fatal(err)
		}
	}
	var selector string
	cs.PrependReactor("list", "pods", func(a k8stesting.Action) (bool, runtime.Object, error) {
		selector = a.(k8stesting.ListAction).GetListRestrictions().Labels.String()
		return false, nil, nil
	})
	pods, err := c.ListRunnerPods(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if selector != "app.kubernetes.io/component=runner" {
		t.Errorf("selector = %q", selector)
	}
	if len(pods) != 2 {
		t.Errorf("got %d pods", len(pods))
	}
}

func TestDeletePodAndForceDelete(t *testing.T) {
	cs, c := newFake(t)
	var grace []*int64
	cs.PrependReactor("delete", "pods", func(a k8stesting.Action) (bool, runtime.Object, error) {
		grace = append(grace, a.(k8stesting.DeleteActionImpl).DeleteOptions.GracePeriodSeconds)
		return false, nil, nil
	})
	for _, n := range []string{"a", "b"} {
		p := baseParams()
		p.PodName = n
		if err := c.CreateRunner(context.Background(), p); err != nil {
			t.Fatal(err)
		}
	}
	if err := c.DeletePod(context.Background(), "a"); err != nil {
		t.Fatal(err)
	}
	if err := c.ForceDeletePod(context.Background(), "b"); err != nil {
		t.Fatal(err)
	}
	if grace[0] != nil {
		t.Errorf("DeletePod must use the default grace period, got %d", *grace[0])
	}
	if grace[1] == nil || *grace[1] != 0 {
		t.Errorf("ForceDeletePod grace = %v, want 0", grace[1])
	}
	if pods, _ := countObjects(t, cs); pods != 0 {
		t.Errorf("%d pods left", pods)
	}
}

func TestDeleteMissingPodIsNotAnError(t *testing.T) {
	_, c := newFake(t)
	if err := c.DeletePod(context.Background(), "ghost"); err != nil {
		t.Errorf("DeletePod: %v", err)
	}
	if err := c.ForceDeletePod(context.Background(), "ghost"); err != nil {
		t.Errorf("ForceDeletePod: %v", err)
	}
}
