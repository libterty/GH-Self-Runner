package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func env(m map[string]string) func(string) string { return func(k string) string { return m[k] } }

var minimal = map[string]string{
	"CI_LISTENER_REPOS":        "example/repo, example-org/example-repo",
	"CI_LISTENER_RUNNER_IMAGE": "gh-self-runner-runner:1",
	"CI_LISTENER_KUBELET_URL":  "https://10.0.0.5:10250",
	"CI_LISTENER_HARD_MAX":     "20",
}

func TestLoadFromEnvAppliesDefaults(t *testing.T) {
	c, err := Load(env(minimal))
	if err != nil {
		t.Fatal(err)
	}
	if len(c.Repos) != 2 || c.Repos[1] != "example-org/example-repo" {
		t.Errorf("repos = %v", c.Repos)
	}
	if c.HardMax != 20 || c.PerRepoMax != 3 || len(c.RepoMax) != 0 || c.CapacityMin != 2 || c.CapacityStep != 1 || c.MemAvailableMinPercent != 15 || c.CPUMaxPercent != 80 || c.UsageInterval.D() != 30*time.Second || c.MaxWait.D() != 15*time.Minute || c.DemandInterval.D() != 15*time.Second || c.TokenFile != "/run/ci-listener-pat/token" {
		t.Errorf("defaults wrong: %+v", c)
	}
}

func TestFileThenEnvOverride(t *testing.T) {
	path := filepath.Join(t.TempDir(), "c.json")
	if err := os.WriteFile(path, []byte(`{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":3,"maxWait":"20m","scaleSetPrefix":"ex-"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	c, err := Load(env(map[string]string{EnvConfigFile: path, "CI_LISTENER_HARD_MAX": "4"}))
	if err != nil {
		t.Fatal(err)
	}
	if c.HardMax != 4 || c.MaxWait.D() != 20*time.Minute || c.ScaleSetPrefix != "ex-" || c.Repos[0] != "o/a" {
		t.Errorf("config = %+v", c)
	}
}

func TestLoadRejectsBadInput(t *testing.T) {
	dir := t.TempDir()
	unknown := filepath.Join(dir, "u.json")
	_ = os.WriteFile(unknown, []byte(`{"repoz":["o/a"]}`), 0o600)
	cases := map[string]map[string]string{
		"hard max unset": {"CI_LISTENER_HARD_MAX": ""},
		"hard max zero":  {"CI_LISTENER_HARD_MAX": "0"},
		"bad number":     {"CI_LISTENER_HARD_MAX": "x"},
		"bad duration":   {"CI_LISTENER_MAX_WAIT": "soon"},
		"bad repo":       {"CI_LISTENER_REPOS": "justname"},
		"no image":       {"CI_LISTENER_RUNNER_IMAGE": ""},
		"missing file":   {EnvConfigFile: filepath.Join(dir, "nope.json")},
		"unknown field":  {EnvConfigFile: unknown},
		"negative min":   {"CI_LISTENER_CAPACITY_MIN": "-1"},
		"zero step":      {"CI_LISTENER_CAPACITY_STEP": "0"},
		"mem above 100":  {"CI_LISTENER_MEM_AVAILABLE_MIN_PERCENT": "100.5"},
		"mem negative":   {"CI_LISTENER_MEM_AVAILABLE_MIN_PERCENT": "-1"},
		"mem NaN":        {"CI_LISTENER_MEM_AVAILABLE_MIN_PERCENT": "NaN"},
		"cpu above 100":  {"CI_LISTENER_CPU_MAX_PERCENT": "101"},
		"cpu negative":   {"CI_LISTENER_CPU_MAX_PERCENT": "-0.1"},
		"cpu NaN":        {"CI_LISTENER_CPU_MAX_PERCENT": "NaN"},
		"bad percent":    {"CI_LISTENER_CPU_MAX_PERCENT": "high"},
		"zero interval":  {"CI_LISTENER_USAGE_INTERVAL": "0s"},
	}
	for name, over := range cases {
		m := map[string]string{}
		for k, v := range minimal {
			m[k] = v
		}
		for k, v := range over {
			m[k] = v
		}
		if name == "no image" {
			delete(m, "CI_LISTENER_RUNNER_IMAGE")
		}
		if _, err := Load(env(m)); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestCapacityMapsSettings(t *testing.T) {
	c, _ := Load(env(minimal))
	cc := c.Capacity()
	if cc.Min != 2 || cc.Max != 20 || cc.MemAvailableMinPercent != 15 || cc.CPUMaxPercent != 80 || cc.Step != 1 || cc.MaxAge != 90*time.Second {
		t.Errorf("capacity = %+v", cc)
	}
}

func TestUsageSettingsComeFromTheFileAndTheEnv(t *testing.T) {
	path := writeConfig(t, `{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":4,
		"capacityMin":1,"capacityStep":2,"memAvailableMinPercent":20,"cpuMaxPercent":70,"usageInterval":"10s"}`)
	c, err := Load(env(map[string]string{EnvConfigFile: path, "CI_LISTENER_CPU_MAX_PERCENT": "65.5"}))
	if err != nil {
		t.Fatal(err)
	}
	cc := c.Capacity()
	if cc.Min != 1 || cc.Step != 2 || cc.MemAvailableMinPercent != 20 || cc.CPUMaxPercent != 65.5 || cc.MaxAge != 30*time.Second {
		t.Errorf("capacity = %+v", cc)
	}
}

func TestTheOldPSIKeysAreRejected(t *testing.T) {
	for _, key := range []string{"psiMin", "psiMemory", "psiCpu", "psiStep", "psiInterval"} {
		path := writeConfig(t, `{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":4,"`+key+`":1}`)
		if _, err := Load(env(map[string]string{EnvConfigFile: path})); err == nil {
			t.Errorf("%s: accepted", key)
		}
	}
}

func TestThresholdBoundsAreAccepted(t *testing.T) {
	for _, body := range []string{
		`"memAvailableMinPercent":0,"cpuMaxPercent":0`,
		`"memAvailableMinPercent":100,"cpuMaxPercent":100`,
	} {
		path := writeConfig(t, `{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":4,`+body+`}`)
		if _, err := Load(env(map[string]string{EnvConfigFile: path})); err != nil {
			t.Errorf("%s: %v", body, err)
		}
	}
}

func TestReadToken(t *testing.T) {
	dir := t.TempDir()
	ok := filepath.Join(dir, "t")
	_ = os.WriteFile(ok, []byte("ghp_secret\n"), 0o600)
	if got, err := ReadToken(ok); err != nil || got != "ghp_secret" {
		t.Fatalf("token = %q, %v", got, err)
	}
	empty := filepath.Join(dir, "e")
	_ = os.WriteFile(empty, []byte(" \n"), 0o600)
	if _, err := ReadToken(empty); err == nil {
		t.Error("empty token accepted")
	}
	if _, err := ReadToken(filepath.Join(dir, "none")); err == nil || strings.Contains(err.Error(), "ghp_") {
		t.Errorf("missing file: %v", err)
	}
}

func writeConfig(t *testing.T, body string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "c.json")
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestRepoCapsUseTheOverrideOrTheDefault(t *testing.T) {
	path := writeConfig(t, `{"repos":["o/a","o/b"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":20,"perRepoMax":3,"repoMax":{"o/b":7}}`)
	c, err := Load(env(map[string]string{EnvConfigFile: path}))
	if err != nil {
		t.Fatal(err)
	}
	if got := c.RepoCaps(); len(got) != 2 || got["o/a"] != 3 || got["o/b"] != 7 {
		t.Errorf("RepoCaps = %v", got)
	}
}

func TestPerRepoMaxFromEnv(t *testing.T) {
	m := map[string]string{"CI_LISTENER_PER_REPO_MAX": "2"}
	for k, v := range minimal {
		m[k] = v
	}
	c, err := Load(env(m))
	if err != nil {
		t.Fatal(err)
	}
	if c.PerRepoMax != 2 {
		t.Errorf("perRepoMax = %d", c.PerRepoMax)
	}
}

func TestRepoCapsAreValidated(t *testing.T) {
	for name, body := range map[string]string{
		"default zero":           `"perRepoMax":0`,
		"default above hardMax":  `"perRepoMax":21`,
		"override zero":          `"repoMax":{"o/a":0}`,
		"override above hardMax": `"repoMax":{"o/a":21}`,
		"override of other repo": `"repoMax":{"o/zzz":3}`,
		"default above set max":  `"hardMax":5,"perRepoMax":6`,
		"override above set max": `"hardMax":5,"repoMax":{"o/a":7}`,
	} {
		path := writeConfig(t, `{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k",`+body+`}`)
		if _, err := Load(env(map[string]string{EnvConfigFile: path})); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestHardMaxHasNoProgramCeiling(t *testing.T) {
	path := writeConfig(t, `{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":50,"repoMax":{"o/a":40}}`)
	c, err := Load(env(map[string]string{EnvConfigFile: path}))
	if err != nil {
		t.Fatal(err)
	}
	if c.HardMax != 50 || c.Capacity().Max != 50 {
		t.Errorf("hardMax = %d, capacity max = %d, want 50 from the config", c.HardMax, c.Capacity().Max)
	}
}

func TestHardMaxIsRequired(t *testing.T) {
	path := writeConfig(t, `{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k"}`)
	if _, err := Load(env(map[string]string{EnvConfigFile: path})); err == nil {
		t.Error("a config without hardMax was accepted")
	}
}

func appArmorFile(t *testing.T, extra string) func(string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "c.json")
	body := `{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":3` + extra + `}`
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	return env(map[string]string{EnvConfigFile: path})
}

func TestAppArmorProfileFromFile(t *testing.T) {
	cases := []struct{ name, extra, want string }{
		{"set", `,"appArmorProfile":"` + RunnerAppArmorProfile + `"`, RunnerAppArmorProfile},
		{"missing", ``, ""},
		{"empty", `,"appArmorProfile":""`, ""},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			c, err := Load(appArmorFile(t, tc.extra))
			if err != nil {
				t.Fatal(err)
			}
			if c.AppArmorProfile != tc.want {
				t.Errorf("AppArmorProfile = %q, want %q", c.AppArmorProfile, tc.want)
			}
		})
	}
}

func TestAppArmorProfileHasNoEnvVariable(t *testing.T) {
	m := map[string]string{}
	for k, v := range minimal {
		m[k] = v
	}
	m["CI_LISTENER_APPARMOR_PROFILE"] = RunnerAppArmorProfile
	c, err := Load(env(m))
	if err != nil {
		t.Fatal(err)
	}
	if c.AppArmorProfile != "" {
		t.Errorf("AppArmorProfile = %q, the config file is the only input", c.AppArmorProfile)
	}
}

func TestAppArmorProfileIsValidated(t *testing.T) {
	for _, bad := range []string{
		"other", "unconfined", "gh-self-runner-runner\n", " gh-self-runner-runner",
		"gh-self-runner-runner (enforce)", "../x", "gh-self-runner-runner-x",
	} {
		c := Defaults()
		c.Repos, c.HardMax, c.RunnerImage, c.KubeletURL = []string{"o/a"}, 3, "i", "https://k"
		c.AppArmorProfile = bad
		err := c.Validate()
		if err == nil || !strings.Contains(err.Error(), "appArmorProfile") {
			t.Errorf("%q: err = %v, want an appArmorProfile error", bad, err)
		}
	}
	for _, good := range []string{"", RunnerAppArmorProfile} {
		c := Defaults()
		c.Repos, c.HardMax, c.RunnerImage, c.KubeletURL = []string{"o/a"}, 3, "i", "https://k"
		c.AppArmorProfile = good
		if err := c.Validate(); err != nil {
			t.Errorf("%q: %v", good, err)
		}
	}
}
