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
	"CI_LISTENER_REPOS":        "example/repo, libterty/floci-bedrock-cli-demo-ci",
	"CI_LISTENER_RUNNER_IMAGE": "gh-self-runner-runner:1",
	"CI_LISTENER_KUBELET_URL":  "https://10.0.0.5:10250",
	"CI_LISTENER_HARD_MAX":     "20",
}

func TestLoadFromEnvAppliesDefaults(t *testing.T) {
	c, err := Load(env(minimal))
	if err != nil {
		t.Fatal(err)
	}
	if len(c.Repos) != 2 || c.Repos[1] != "libterty/floci-bedrock-cli-demo-ci" {
		t.Errorf("repos = %v", c.Repos)
	}
	if c.HardMax != 20 || c.PerRepoMax != 3 || len(c.RepoMax) != 0 || c.PSIMin != 2 || c.MaxWait.D() != 15*time.Minute || c.DemandInterval.D() != 15*time.Second || c.TokenFile != "/run/ci-listener-pat/token" {
		t.Errorf("defaults wrong: %+v", c)
	}
}

func TestFileThenEnvOverride(t *testing.T) {
	path := filepath.Join(t.TempDir(), "c.json")
	if err := os.WriteFile(path, []byte(`{"repos":["o/a"],"runnerImage":"i","kubeletUrl":"https://k","hardMax":3,"maxWait":"20m","scaleSetPrefix":"gc-"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	c, err := Load(env(map[string]string{EnvConfigFile: path, "CI_LISTENER_HARD_MAX": "4"}))
	if err != nil {
		t.Fatal(err)
	}
	if c.HardMax != 4 || c.MaxWait.D() != 20*time.Minute || c.ScaleSetPrefix != "gc-" || c.Repos[0] != "o/a" {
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
	if cc.Min != 2 || cc.Max != 20 || cc.MemThreshold != 10 || cc.CPUThreshold != 60 || cc.MaxAge != 90*time.Second {
		t.Errorf("capacity = %+v", cc)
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
