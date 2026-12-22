// Package kube builds the runner Pod the listener creates and talks to the
// Kubernetes API about it. The Pod comes from one fixed template in this file
// (docs/spec/ci-runner.md#runner-pod-isolation); job metadata can only reach
// env vars, labels and annotations, never a security field.
package kube

import (
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/utils/ptr"
)

// Values copied from group_vars/all/github_runner.yml and the StatefulSet
// template. Change them there first, then here.
const (
	managedByValue = "gh-self-runner"
	runnerUID      = int64(1001)
	priorityClass  = "ci-runner-low"
	serviceAccount = "ci-runner"

	// Provisional ephemeral-storage values: work (20Gi) + cache (5Gi) + tmp (1Gi)
	// emptyDirs must fit under the limit or the kubelet evicts the Pod.
	ephemeralRequest = "2Gi"
	ephemeralLimit   = "25Gi"

	workSizeLimit  = "20Gi"
	cacheSizeLimit = "5Gi"
	tmpSizeLimit   = "1Gi"

	runnerContainer = "runner"
	jitEnvName      = "ACTIONS_RUNNER_INPUT_JITCONFIG"
	jitSecretKey    = "jitconfig"

	// runnerImageEnvName tells the job which runner image it runs on. The CI
	// gate in each repo (scripts/ci_gate.py) puts it in the pass-record key;
	// the tag already identifies the image content (bundle_ci_runner_tag).
	runnerImageEnvName = "GH_SELF_RUNNER_IMAGE"

	labelName      = "app.kubernetes.io/name"
	labelComponent = "app.kubernetes.io/component"
	labelManagedBy = "gh-self-runner/managed-by"
	labelScaleSet  = "gh-self-runner/scale-set"
	labelJobRepo   = "gh-self-runner/job-repo"
	labelJobRef    = "gh-self-runner/job-ref"
	labelJobEvent  = "gh-self-runner/job-event"
	annJobRepo     = "gh-self-runner/job-repo"
	annJobRef      = "gh-self-runner/job-ref"
	annJobEvent    = "gh-self-runner/job-event"
	componentValue = "runner"
	nameValue      = "ci-runner"
)

// runnerArgs is the image entrypoint mode that starts a runner from
// ACTIONS_RUNNER_INPUT_JITCONFIG with no registration step. The current
// entrypoint only has register and run, so the image needs this mode added.
var runnerArgs = []string{"jit"}

var runnerNameservers = []string{"1.1.1.1", "8.8.8.8"}

// RunnerParams is everything that may vary between runner Pods.
type RunnerParams struct {
	PodName      string
	ScaleSetName string
	Image        string
	// AppArmorProfile is a Localhost profile name for the Pod, or "" for none.
	// Trusted listener config, never job metadata.
	AppArmorProfile string
	JITConfig       string // secret: only ever written to the Secret
	// Job metadata: untrusted, only reaches env, labels and annotations.
	Repo  string
	Ref   string
	Event string
}

// RunnerPod returns the runner Pod and its jit-<pod> Secret. The Secret has no
// ownerReference yet; call BindSecretOwner once the Pod has a UID.
func RunnerPod(p RunnerParams) (*corev1.Pod, *corev1.Secret) {
	secretName := "jit-" + p.PodName

	pod := &corev1.Pod{
		TypeMeta: metav1.TypeMeta{APIVersion: "v1", Kind: "Pod"},
		ObjectMeta: metav1.ObjectMeta{
			Name: p.PodName,
			Labels: map[string]string{
				labelName:      nameValue,
				labelComponent: componentValue,
				labelManagedBy: managedByValue,
				labelScaleSet:  sanitizeLabelValue(p.ScaleSetName),
				labelJobRepo:   sanitizeLabelValue(p.Repo),
				labelJobRef:    sanitizeLabelValue(p.Ref),
				labelJobEvent:  sanitizeLabelValue(p.Event),
			},
			Annotations: map[string]string{
				annJobRepo:  cleanMetadata(p.Repo),
				annJobRef:   cleanMetadata(p.Ref),
				annJobEvent: cleanMetadata(p.Event),
			},
		},
		Spec: corev1.PodSpec{
			ServiceAccountName:           serviceAccount,
			PriorityClassName:            priorityClass,
			AutomountServiceAccountToken: ptr.To(false),
			EnableServiceLinks:           ptr.To(false),
			RestartPolicy:                corev1.RestartPolicyNever,
			DNSPolicy:                    corev1.DNSNone,
			DNSConfig: &corev1.PodDNSConfig{
				Nameservers: append([]string(nil), runnerNameservers...),
				Searches:    []string{},
			},
			SecurityContext: &corev1.PodSecurityContext{
				RunAsNonRoot: ptr.To(true),
				RunAsUser:    ptr.To(runnerUID),
				RunAsGroup:   ptr.To(runnerUID),
				FSGroup:      ptr.To(runnerUID),
				// containerd's default seccomp profile. AppArmor comes from the listener config (p.AppArmorProfile) and is
				// off by default: not every kernel has it (OrbStack does not). Admission locks the value per host.
				SeccompProfile: &corev1.SeccompProfile{Type: corev1.SeccompProfileTypeRuntimeDefault},
			},
			TerminationGracePeriodSeconds: ptr.To(int64(30)),
			Containers: []corev1.Container{{
				Name:            runnerContainer,
				Image:           p.Image,
				ImagePullPolicy: corev1.PullNever,
				Args:            append([]string(nil), runnerArgs...),
				Env: []corev1.EnvVar{
					{Name: "LANG", Value: "C.UTF-8"},
					{Name: "LC_ALL", Value: "C.UTF-8"},
					{Name: jitEnvName, ValueFrom: &corev1.EnvVarSource{SecretKeyRef: &corev1.SecretKeySelector{
						LocalObjectReference: corev1.LocalObjectReference{Name: secretName},
						Key:                  jitSecretKey,
					}}},
					{Name: "GH_SELF_RUNNER_JOB_REPO", Value: cleanMetadata(p.Repo)},
					{Name: "GH_SELF_RUNNER_JOB_REF", Value: cleanMetadata(p.Ref)},
					{Name: "GH_SELF_RUNNER_JOB_EVENT", Value: cleanMetadata(p.Event)},
					{Name: runnerImageEnvName, Value: p.Image},
				},
				SecurityContext: &corev1.SecurityContext{
					RunAsNonRoot:             ptr.To(true),
					AllowPrivilegeEscalation: ptr.To(false),
					Capabilities:             &corev1.Capabilities{Drop: []corev1.Capability{"ALL"}},
					SeccompProfile:           &corev1.SeccompProfile{Type: corev1.SeccompProfileTypeRuntimeDefault},
				},
				Resources: corev1.ResourceRequirements{
					Requests: corev1.ResourceList{
						corev1.ResourceCPU:              resource.MustParse("500m"),
						corev1.ResourceMemory:           resource.MustParse("1024Mi"),
						corev1.ResourceEphemeralStorage: resource.MustParse(ephemeralRequest),
					},
					Limits: corev1.ResourceList{
						corev1.ResourceCPU:              resource.MustParse("2000m"),
						corev1.ResourceMemory:           resource.MustParse("2048Mi"),
						corev1.ResourceEphemeralStorage: resource.MustParse(ephemeralLimit),
					},
				},
				VolumeMounts: []corev1.VolumeMount{
					{Name: "work", MountPath: "/home/runner/_work"},
					{Name: "cache", MountPath: "/home/runner/.cache"},
					{Name: "tmp", MountPath: "/tmp"},
				},
			}},
			Volumes: []corev1.Volume{
				emptyDir("work", workSizeLimit),
				emptyDir("cache", cacheSizeLimit),
				emptyDir("tmp", tmpSizeLimit),
			},
		},
	}

	secret := &corev1.Secret{
		TypeMeta: metav1.TypeMeta{APIVersion: "v1", Kind: "Secret"},
		ObjectMeta: metav1.ObjectMeta{
			Name: secretName,
			Labels: map[string]string{
				labelName:      nameValue,
				labelManagedBy: managedByValue,
			},
		},
		Type: corev1.SecretTypeOpaque,
		Data: map[string][]byte{jitSecretKey: []byte(p.JITConfig)},
	}
	if p.AppArmorProfile != "" {
		pod.Spec.SecurityContext.AppArmorProfile = &corev1.AppArmorProfile{
			Type:             corev1.AppArmorProfileTypeLocalhost,
			LocalhostProfile: ptr.To(p.AppArmorProfile),
		}
	}
	return pod, secret
}

func emptyDir(name, sizeLimit string) corev1.Volume {
	q := resource.MustParse(sizeLimit)
	return corev1.Volume{Name: name, VolumeSource: corev1.VolumeSource{EmptyDir: &corev1.EmptyDirVolumeSource{SizeLimit: &q}}}
}

// BindSecretOwner returns a copy of secret owned by pod, so deleting the Pod
// garbage-collects the Secret. pod must already have a UID.
func BindSecretOwner(secret *corev1.Secret, pod *corev1.Pod) *corev1.Secret {
	bound := secret.DeepCopy()
	bound.OwnerReferences = []metav1.OwnerReference{{
		APIVersion: "v1",
		Kind:       "Pod",
		Name:       pod.Name,
		UID:        pod.UID,
	}}
	return bound
}
