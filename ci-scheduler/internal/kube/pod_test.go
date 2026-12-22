package kube

import (
	"encoding/json"
	"flag"
	"os"
	"strings"
	"testing"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/apimachinery/pkg/util/validation"
)

var update = flag.Bool("update", false, "rewrite the golden files")

const testJIT = "JIT-SECRET-eyJhbGciOiJIUzI1NiJ9.AAAA"

func baseParams() RunnerParams {
	return RunnerParams{
		PodName:      "runner-abc12",
		ScaleSetName: "example-ci",
		Image:        "gh-self-runner-runner:2.330.0-0123456789ab",
		JITConfig:    testJIT,
		Repo:         "example/repo",
		Ref:          "refs/heads/main",
		Event:        "push",
	}
}

// assertGolden compares the Pod and Secret for p with the file at path.
func assertGolden(t *testing.T, p RunnerParams, path string) {
	t.Helper()
	pod, secret := RunnerPod(p)
	got, err := json.MarshalIndent(map[string]any{"pod": pod, "secret": secret}, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	got = append(got, '\n')
	if *update {
		if err := os.WriteFile(path, got, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != string(want) {
		t.Errorf("Pod differs from %s (run with -update after reviewing):\n%s", path, got)
	}
}

func TestRunnerPodMatchesGolden(t *testing.T) {
	assertGolden(t, baseParams(), "testdata/runner-pod.golden.json")
}

func appArmorParams() RunnerParams {
	p := baseParams()
	p.AppArmorProfile = "gh-self-runner-runner"
	return p
}

func TestRunnerPodWithAppArmorMatchesGolden(t *testing.T) {
	assertGolden(t, appArmorParams(), "testdata/runner-pod-apparmor.golden.json")
}

// assertSecurityInvariants checks every field the runner isolation spec fixes.
func assertSecurityInvariants(t *testing.T, pod *corev1.Pod, wantProfile string) {
	t.Helper()
	s := pod.Spec
	if s.AutomountServiceAccountToken == nil || *s.AutomountServiceAccountToken {
		t.Error("automountServiceAccountToken must be false")
	}
	if s.EnableServiceLinks == nil || *s.EnableServiceLinks {
		t.Error("enableServiceLinks must be false")
	}
	if s.ServiceAccountName != "ci-runner" || s.PriorityClassName != "ci-runner-low" {
		t.Errorf("serviceAccount/priority = %q/%q", s.ServiceAccountName, s.PriorityClassName)
	}
	if s.HostNetwork || s.HostPID || s.HostIPC || s.RuntimeClassName != nil || s.NodeName != "" {
		t.Error("host namespaces, runtimeClass and nodeName must be unset")
	}
	if s.DNSPolicy != corev1.DNSNone || s.DNSConfig == nil ||
		strings.Join(s.DNSConfig.Nameservers, ",") != "1.1.1.1,8.8.8.8" || len(s.DNSConfig.Searches) != 0 {
		t.Errorf("dns = %v %+v", s.DNSPolicy, s.DNSConfig)
	}
	sc := s.SecurityContext
	if sc == nil || sc.RunAsNonRoot == nil || !*sc.RunAsNonRoot ||
		*sc.RunAsUser != 1001 || *sc.RunAsGroup != 1001 || *sc.FSGroup != 1001 ||
		sc.SeccompProfile == nil || sc.SeccompProfile.Type != corev1.SeccompProfileTypeRuntimeDefault ||
		sc.SeccompProfile.LocalhostProfile != nil {
		t.Errorf("pod securityContext = %+v", sc)
	}
	switch aa := sc.AppArmorProfile; {
	case wantProfile == "" && aa != nil:
		t.Errorf("pod appArmorProfile = %+v, want nil", aa)
	case wantProfile != "" && (aa == nil || aa.Type != corev1.AppArmorProfileTypeLocalhost ||
		aa.LocalhostProfile == nil || *aa.LocalhostProfile != wantProfile):
		t.Errorf("pod appArmorProfile = %+v, want Localhost %q", aa, wantProfile)
	}
	if len(s.InitContainers) != 0 || len(s.Containers) != 1 {
		t.Fatalf("want exactly one container, got %d init and %d", len(s.InitContainers), len(s.Containers))
	}
	c := s.Containers[0]
	csc := c.SecurityContext
	for _, ctr := range append(append([]corev1.Container(nil), s.InitContainers...), s.Containers...) {
		if ctr.SecurityContext != nil && ctr.SecurityContext.AppArmorProfile != nil {
			t.Errorf("container %q must not set appArmorProfile", ctr.Name)
		}
	}
	if csc == nil || *csc.AllowPrivilegeEscalation || !*csc.RunAsNonRoot ||
		csc.Privileged != nil && *csc.Privileged ||
		csc.Capabilities == nil || len(csc.Capabilities.Drop) != 1 || csc.Capabilities.Drop[0] != "ALL" ||
		len(csc.Capabilities.Add) != 0 ||
		csc.SeccompProfile == nil || csc.SeccompProfile.Type != corev1.SeccompProfileTypeRuntimeDefault ||
		csc.AppArmorProfile != nil {
		t.Errorf("container securityContext = %+v", csc)
	}
	if c.Name != "runner" || c.ImagePullPolicy != corev1.PullNever {
		t.Errorf("container = %q pull %q", c.Name, c.ImagePullPolicy)
	}
	for _, v := range s.Volumes {
		if v.HostPath != nil || v.Secret != nil || v.ConfigMap != nil || v.PersistentVolumeClaim != nil {
			t.Errorf("volume %q must be emptyDir only", v.Name)
		}
		if v.EmptyDir == nil || v.EmptyDir.SizeLimit == nil {
			t.Errorf("volume %q needs an emptyDir sizeLimit", v.Name)
		}
	}
	if len(s.Volumes) != 3 {
		t.Errorf("want 3 volumes, got %d", len(s.Volumes))
	}
	if _, ok := c.Resources.Limits["nvidia.com/gpu"]; ok {
		t.Error("must not request a GPU")
	}
	want := map[corev1.ResourceName][2]string{
		corev1.ResourceCPU:              {"500m", "2"},
		corev1.ResourceMemory:           {"1Gi", "2Gi"},
		corev1.ResourceEphemeralStorage: {"2Gi", "25Gi"},
	}
	for name, rl := range want {
		req, lim := c.Resources.Requests[name], c.Resources.Limits[name]
		if req.Cmp(resource.MustParse(rl[0])) != 0 || lim.Cmp(resource.MustParse(rl[1])) != 0 {
			t.Errorf("%s requests/limits = %s/%s, want %s/%s", name, req.String(), lim.String(), rl[0], rl[1])
		}
	}
	if len(c.Resources.Requests) != 3 || len(c.Resources.Limits) != 3 {
		t.Errorf("unexpected resources: %+v", c.Resources)
	}
	if s.RestartPolicy != corev1.RestartPolicyNever {
		t.Errorf("restartPolicy = %s", s.RestartPolicy)
	}
}

func envNames(c corev1.Container) []string {
	var names []string
	for _, e := range c.Env {
		names = append(names, e.Name)
	}
	return names
}

func TestRunnerPodSecurityInvariants(t *testing.T) {
	for name, p := range map[string]RunnerParams{"no profile": baseParams(), "apparmor": appArmorParams()} {
		t.Run(name, func(t *testing.T) {
			pod, _ := RunnerPod(p)
			assertSecurityInvariants(t, pod, p.AppArmorProfile)
		})
	}
}

func TestRunnerPodLabelsAndEnv(t *testing.T) {
	pod, secret := RunnerPod(baseParams())
	for _, l := range []map[string]string{pod.Labels, secret.Labels} {
		if l["gh-self-runner/managed-by"] != "gh-self-runner" || l["app.kubernetes.io/name"] != "ci-runner" {
			t.Errorf("labels = %v", l)
		}
	}
	if pod.Labels["app.kubernetes.io/component"] != "runner" || pod.Labels["gh-self-runner/scale-set"] != "example-ci" {
		t.Errorf("labels = %v", pod.Labels)
	}
	if secret.Name != "jit-runner-abc12" || string(secret.Data["jitconfig"]) != testJIT {
		t.Errorf("secret = %q %v", secret.Name, secret.Data)
	}
	var jitRef *corev1.EnvVar
	for i, e := range pod.Spec.Containers[0].Env {
		if e.Name == "ACTIONS_RUNNER_INPUT_JITCONFIG" {
			jitRef = &pod.Spec.Containers[0].Env[i]
		}
	}
	if jitRef == nil || jitRef.Value != "" || jitRef.ValueFrom.SecretKeyRef.Name != "jit-runner-abc12" ||
		jitRef.ValueFrom.SecretKeyRef.Key != "jitconfig" {
		t.Errorf("JIT env = %+v", jitRef)
	}
}

// The CI gate reads GH_SELF_RUNNER_IMAGE as the runner image identity, so it
// must be a plain value equal to the configured image and follow it.
func TestRunnerPodExposesItsImageToTheJob(t *testing.T) {
	imageEnv := func(p RunnerParams) *corev1.EnvVar {
		pod, _ := RunnerPod(p)
		c := pod.Spec.Containers[0]
		var found *corev1.EnvVar
		for i, e := range c.Env {
			if e.Name == "GH_SELF_RUNNER_IMAGE" {
				if found != nil {
					t.Fatal("GH_SELF_RUNNER_IMAGE set twice")
				}
				found = &c.Env[i]
			}
		}
		if found == nil {
			t.Fatal("GH_SELF_RUNNER_IMAGE not set")
		}
		if found.ValueFrom != nil {
			t.Errorf("GH_SELF_RUNNER_IMAGE must be a plain value, got %+v", found.ValueFrom)
		}
		if found.Value != c.Image {
			t.Errorf("GH_SELF_RUNNER_IMAGE = %q, container image = %q", found.Value, c.Image)
		}
		return found
	}
	p := baseParams()
	if got := imageEnv(p).Value; got != p.Image {
		t.Errorf("GH_SELF_RUNNER_IMAGE = %q, want %q", got, p.Image)
	}
	p.Image = "gh-self-runner-runner:2.338.2-e3514b322c2b"
	if got := imageEnv(p).Value; got != p.Image {
		t.Errorf("after changing the image: GH_SELF_RUNNER_IMAGE = %q, want %q", got, p.Image)
	}
}

func TestRunnerPodHostileJobMetadata(t *testing.T) {
	hostile := []string{
		"evil\nvalue",
		`quo"te'`,
		"hostPath: /etc",
		"$(ACTIONS_RUNNER_INPUT_JITCONFIG)",
		strings.Repeat("a", 5000),
		"\u5206\u652f/\u65e5\u672c\u8a9e-🚀",
		"",
		"UPPER/with spaces",
	}
	clean, _ := RunnerPod(baseParams())
	wantEnv := envNames(clean.Spec.Containers[0])
	for _, profile := range []string{"", "gh-self-runner-runner"} {
		for _, h := range hostile {
			p := baseParams()
			p.AppArmorProfile = profile
			p.Repo, p.Ref, p.Event = h, h, h
			pod, _ := RunnerPod(p)

			assertSecurityInvariants(t, pod, profile)
			if got := envNames(pod.Spec.Containers[0]); strings.Join(got, ",") != strings.Join(wantEnv, ",") {
				t.Errorf("%q: env names = %v, want %v", h, got, wantEnv)
			}
			for k, v := range pod.Labels {
				if errs := validation.IsQualifiedName(k); len(errs) > 0 {
					t.Errorf("%q: label key %q invalid: %v", h, k, errs)
				}
				if errs := validation.IsValidLabelValue(v); len(errs) > 0 {
					t.Errorf("%q: label %s=%q invalid: %v", h, k, v, errs)
				}
			}
			for _, e := range pod.Spec.Containers[0].Env {
				if strings.Contains(e.Value, "$(") && !strings.Contains(e.Value, "$$(") {
					t.Errorf("%q: env %s=%q has an unescaped $(", h, e.Name, e.Value)
				}
				if len(e.Value) > 1100 {
					t.Errorf("%q: env %s not truncated", h, e.Name)
				}
			}
			for k, v := range pod.Annotations {
				if len(v) > 1100 || strings.ContainsAny(v, "\n\r") {
					t.Errorf("%q: annotation %s unsafe", h, k)
				}
			}
		}
	}
}

func TestSanitizeLabelValue(t *testing.T) {
	long := strings.Repeat("a", 100)
	cases := []struct{ in, want string }{
		{"repo", "repo"},
		{"Example/Repo", "example-repo"},
		{"Push", "push"},
		{"-x-", "x"},
		{"a.b-c", "a.b-c"},
	}
	for _, c := range cases {
		if got := sanitizeLabelValue(c.in); got != c.want {
			t.Errorf("sanitize(%q) = %q, want %q", c.in, got, c.want)
		}
	}
	for _, in := range []string{long, "", "\u65e5\u672c\u8a9e", "🚀"} {
		got := sanitizeLabelValue(in)
		if errs := validation.IsValidLabelValue(got); len(errs) > 0 || got == "" || len(got) > 63 {
			t.Errorf("sanitize(%q) = %q invalid", in, got)
		}
	}
	if sanitizeLabelValue(long) == sanitizeLabelValue(long+"b") {
		t.Error("hash fallback must distinguish different inputs")
	}
}

func TestJITConfigOnlyInSecret(t *testing.T) {
	pod, secret := RunnerPod(baseParams())
	raw, err := json.Marshal(pod)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(raw), testJIT) {
		t.Error("JIT config leaked into the Pod")
	}
	if string(secret.Data["jitconfig"]) != testJIT {
		t.Error("JIT config missing from the Secret")
	}
}

func TestBindSecretOwner(t *testing.T) {
	pod, secret := RunnerPod(baseParams())
	pod.UID = types.UID("uid-1")
	bound := BindSecretOwner(secret, pod)
	if len(secret.OwnerReferences) != 0 {
		t.Error("BindSecretOwner must not mutate its input")
	}
	if len(bound.OwnerReferences) != 1 {
		t.Fatalf("ownerReferences = %v", bound.OwnerReferences)
	}
	o := bound.OwnerReferences[0]
	if o.Kind != "Pod" || o.APIVersion != "v1" || o.Name != pod.Name || o.UID != "uid-1" {
		t.Errorf("ownerReference = %+v", o)
	}
}
