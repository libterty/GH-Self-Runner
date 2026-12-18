package kube

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
)

const cleanupTimeout = 10 * time.Second

// PodClient is the listener's view of runner Pods in one namespace.
type PodClient interface {
	// ListRunnerPods returns every Pod labelled component=runner.
	ListRunnerPods(ctx context.Context) ([]corev1.Pod, error)
	// CreateRunner creates the Pod, then its owned jit Secret. If any step
	// fails nothing is left behind.
	CreateRunner(ctx context.Context, p RunnerParams) error
	// DeletePod deletes with the Pod's own grace period. A missing Pod is not an error.
	DeletePod(ctx context.Context, name string) error
	// ForceDeletePod deletes with grace period 0. A missing Pod is not an error.
	ForceDeletePod(ctx context.Context, name string) error
}

type podClient struct {
	cs        kubernetes.Interface
	namespace string
}

// NewPodClient returns a PodClient backed by client-go.
func NewPodClient(cs kubernetes.Interface, namespace string) PodClient {
	return &podClient{cs: cs, namespace: namespace}
}

func (c *podClient) ListRunnerPods(ctx context.Context) ([]corev1.Pod, error) {
	list, err := c.cs.CoreV1().Pods(c.namespace).List(ctx, metav1.ListOptions{
		LabelSelector: labelComponent + "=" + componentValue,
	})
	if err != nil {
		return nil, fmt.Errorf("list runner pods: %w", err)
	}
	return list.Items, nil
}

func (c *podClient) CreateRunner(ctx context.Context, p RunnerParams) error {
	pod, secret := RunnerPod(p)
	pod.Namespace, secret.Namespace = c.namespace, c.namespace

	created, err := c.cs.CoreV1().Pods(c.namespace).Create(ctx, pod, metav1.CreateOptions{})
	if err != nil {
		return fmt.Errorf("create pod %s: %w", p.PodName, err)
	}
	// The Pod just started and may wait briefly for the Secret; kubelet retries.
	_, err = c.cs.CoreV1().Secrets(c.namespace).Create(ctx, BindSecretOwner(secret, created), metav1.CreateOptions{})
	if err == nil {
		return nil
	}
	// Clean up even when ctx is already cancelled, or an unowned Pod would hold a slot.
	cleanupCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), cleanupTimeout)
	defer cancel()
	werr := redact(fmt.Errorf("create secret %s: %w", secret.Name, err), p.JITConfig)
	if derr := c.DeletePod(cleanupCtx, p.PodName); derr != nil {
		return errors.Join(werr, fmt.Errorf("clean up pod %s: %w", p.PodName, derr))
	}
	return werr
}

func (c *podClient) DeletePod(ctx context.Context, name string) error {
	return c.delete(ctx, name, metav1.DeleteOptions{})
}

func (c *podClient) ForceDeletePod(ctx context.Context, name string) error {
	zero := int64(0)
	return c.delete(ctx, name, metav1.DeleteOptions{GracePeriodSeconds: &zero})
}

func (c *podClient) delete(ctx context.Context, name string, opts metav1.DeleteOptions) error {
	err := c.cs.CoreV1().Pods(c.namespace).Delete(ctx, name, opts)
	if err != nil && !apierrors.IsNotFound(err) {
		return fmt.Errorf("delete pod %s: %w", name, err)
	}
	return nil
}

// IsQuotaRejected reports whether err is the API server refusing a Pod because
// it would exceed the namespace ResourceQuota (HTTP 403, "exceeded quota").
func IsQuotaRejected(err error) bool {
	return err != nil && apierrors.IsForbidden(err) && strings.Contains(err.Error(), "exceeded quota")
}

// redactedError prints without the secret but still unwraps to the original,
// so errors.As and IsQuotaRejected keep working.
type redactedError struct {
	msg string
	err error
}

func (e *redactedError) Error() string { return e.msg }
func (e *redactedError) Unwrap() error { return e.err }

func redact(err error, secret string) error {
	if secret == "" {
		return err
	}
	return &redactedError{msg: strings.ReplaceAll(err.Error(), secret, "[redacted]"), err: err}
}
