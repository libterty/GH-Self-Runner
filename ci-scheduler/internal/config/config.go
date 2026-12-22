// Package config loads the listener's settings from an optional JSON file and
// environment variables. The GitHub token is never part of it: it is read from
// a file by the caller, so it cannot show up in argv, env dumps or logs.
package config

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/capacity"
)

const (
	// EnvConfigFile names the JSON file; the variables below override it.
	EnvConfigFile = "CI_LISTENER_CONFIG"

	DefaultTokenFile = "/run/ci-listener-pat/token"

	// RunnerAppArmorProfile is the only profile name appArmorProfile accepts
	// besides "". The host loads it; admission pins runner Pods to it.
	RunnerAppArmorProfile = "gh-self-runner-runner"
)

// Duration is a JSON string like "15s".
type Duration time.Duration

func (d *Duration) UnmarshalJSON(b []byte) error {
	var s string
	if err := json.Unmarshal(b, &s); err != nil {
		return fmt.Errorf("duration must be a string like \"15s\": %w", err)
	}
	v, err := time.ParseDuration(s)
	if err != nil {
		return err
	}
	*d = Duration(v)
	return nil
}

func (d Duration) D() time.Duration { return time.Duration(d) }

// Config is the listener's complete setting.
type Config struct {
	Repos          []string `json:"repos"`          // owner/name
	ScaleSetPrefix string   `json:"scaleSetPrefix"` // prepended to every scale set name
	HardMax        int      `json:"hardMax"`        // runners at once, required, >= 1
	// PerRepoMax is how many slots one repo may hold at once unless RepoMax
	// names it; both are 1..hardMax (docs/spec/ci-runner.md#per-repository-cap).
	PerRepoMax  int            `json:"perRepoMax"`
	RepoMax     map[string]int `json:"repoMax"`     // owner/name -> slots
	CapacityMin int            `json:"capacityMin"` // lowest slot limit
	// Node usage thresholds (percent, 0 to 100): available memory below MemAvailableMinPercent drops the limit to the minimum,
	// and CPU usage above CPUMaxPercent reduces it by one CapacityStep.
	MemAvailableMinPercent float64  `json:"memAvailableMinPercent"`
	CPUMaxPercent          float64  `json:"cpuMaxPercent"`
	CapacityStep           int      `json:"capacityStep"`   // most the limit may change per usage reading
	DemandInterval         Duration `json:"demandInterval"` // GitHub queue read
	UsageInterval          Duration `json:"usageInterval"`  // how often node usage is read
	MaxWait                Duration `json:"maxWait"`        // pull request aging
	RunnerImage            string   `json:"runnerImage"`    //
	Namespace              string   `json:"namespace"`      //
	TokenFile              string   `json:"tokenFile"`      //
	KubeletURL             string   `json:"kubeletUrl"`     // https://<node ip>:10250
	GitHubURL              string   `json:"githubUrl"`      //
	GitHubAPIURL           string   `json:"githubApiUrl"`   //
	// AppArmorProfile is "" (no profile) or RunnerAppArmorProfile. It has no
	// environment variable: the config file is its only input.
	AppArmorProfile string `json:"appArmorProfile"`
}

// Defaults are the provisional values from docs/spec/ci-runner.md#configuration.
func Defaults() Config {
	cc := capacity.DefaultConfig()
	return Config{
		PerRepoMax:             3,
		CapacityMin:            cc.Min,
		MemAvailableMinPercent: cc.MemAvailableMinPercent,
		CPUMaxPercent:          cc.CPUMaxPercent,
		CapacityStep:           cc.Step,
		DemandInterval:         Duration(15 * time.Second),
		UsageInterval:          Duration(30 * time.Second),
		MaxWait:                Duration(15 * time.Minute),
		Namespace:              "ci-runners",
		TokenFile:              DefaultTokenFile,
		GitHubURL:              "https://github.com",
		GitHubAPIURL:           "https://api.github.com",
	}
}

// Load applies defaults, then the JSON file named by CI_LISTENER_CONFIG (if
// set), then the CI_LISTENER_* variables, then validates.
func Load(getenv func(string) string) (Config, error) {
	c := Defaults()
	if path := getenv(EnvConfigFile); path != "" {
		b, err := os.ReadFile(path)
		if err != nil {
			return Config{}, fmt.Errorf("read config: %w", err)
		}
		dec := json.NewDecoder(strings.NewReader(string(b)))
		dec.DisallowUnknownFields()
		if err := dec.Decode(&c); err != nil {
			return Config{}, fmt.Errorf("parse config %s: %w", path, err)
		}
	}
	if err := applyEnv(&c, getenv); err != nil {
		return Config{}, err
	}
	return c, c.Validate()
}

func applyEnv(c *Config, getenv func(string) string) error {
	var errs []error
	str := func(name string, dst *string) {
		if v := getenv("CI_LISTENER_" + name); v != "" {
			*dst = v
		}
	}
	num := func(name string, dst *int) {
		if v := getenv("CI_LISTENER_" + name); v != "" {
			n, err := strconv.Atoi(v)
			if err != nil {
				errs = append(errs, fmt.Errorf("CI_LISTENER_%s: %w", name, err))
				return
			}
			*dst = n
		}
	}
	flt := func(name string, dst *float64) {
		if v := getenv("CI_LISTENER_" + name); v != "" {
			f, err := strconv.ParseFloat(v, 64)
			if err != nil {
				errs = append(errs, fmt.Errorf("CI_LISTENER_%s: %w", name, err))
				return
			}
			*dst = f
		}
	}
	dur := func(name string, dst *Duration) {
		if v := getenv("CI_LISTENER_" + name); v != "" {
			d, err := time.ParseDuration(v)
			if err != nil {
				errs = append(errs, fmt.Errorf("CI_LISTENER_%s: %w", name, err))
				return
			}
			*dst = Duration(d)
		}
	}
	if v := getenv("CI_LISTENER_REPOS"); v != "" {
		c.Repos = nil
		for _, r := range strings.Split(v, ",") {
			if r = strings.TrimSpace(r); r != "" {
				c.Repos = append(c.Repos, r)
			}
		}
	}
	str("SCALE_SET_PREFIX", &c.ScaleSetPrefix)
	str("RUNNER_IMAGE", &c.RunnerImage)
	str("NAMESPACE", &c.Namespace)
	str("TOKEN_FILE", &c.TokenFile)
	str("KUBELET_URL", &c.KubeletURL)
	num("HARD_MAX", &c.HardMax)
	num("PER_REPO_MAX", &c.PerRepoMax)
	num("CAPACITY_MIN", &c.CapacityMin)
	num("CAPACITY_STEP", &c.CapacityStep)
	flt("MEM_AVAILABLE_MIN_PERCENT", &c.MemAvailableMinPercent)
	flt("CPU_MAX_PERCENT", &c.CPUMaxPercent)
	dur("DEMAND_INTERVAL", &c.DemandInterval)
	dur("USAGE_INTERVAL", &c.UsageInterval)
	dur("MAX_WAIT", &c.MaxWait)
	return errors.Join(errs...)
}

// Validate rejects settings the listener cannot run with.
func (c Config) Validate() error {
	var errs []error
	if len(c.Repos) == 0 {
		errs = append(errs, errors.New("repos is empty"))
	}
	for _, r := range c.Repos {
		if o, n, ok := strings.Cut(r, "/"); !ok || o == "" || n == "" || strings.Contains(n, "/") {
			errs = append(errs, fmt.Errorf("repo %q is not owner/name", r))
		}
	}
	if c.HardMax < 1 {
		errs = append(errs, fmt.Errorf("hardMax %d must be at least 1 (github_runner_max_runners)", c.HardMax))
	}
	if c.PerRepoMax < 1 || c.PerRepoMax > c.HardMax {
		errs = append(errs, fmt.Errorf("perRepoMax %d is outside 1..hardMax (%d)", c.PerRepoMax, c.HardMax))
	}
	for repo, n := range c.RepoMax {
		if !slices.Contains(c.Repos, repo) {
			errs = append(errs, fmt.Errorf("repoMax names %q, which is not in repos", repo))
		}
		if n < 1 || n > c.HardMax {
			errs = append(errs, fmt.Errorf("repoMax[%q] %d is outside 1..hardMax (%d)", repo, n, c.HardMax))
		}
	}
	if c.CapacityMin < 0 || c.CapacityStep < 1 {
		errs = append(errs, errors.New("capacityMin must be >= 0 and capacityStep >= 1"))
	}
	// NaN compares false with every number, so test "in range" and negate it; that rejects NaN too.
	if !(c.MemAvailableMinPercent >= 0 && c.MemAvailableMinPercent <= 100) {
		errs = append(errs, fmt.Errorf("memAvailableMinPercent %v is outside 0..100", c.MemAvailableMinPercent))
	}
	if !(c.CPUMaxPercent >= 0 && c.CPUMaxPercent <= 100) {
		errs = append(errs, fmt.Errorf("cpuMaxPercent %v is outside 0..100", c.CPUMaxPercent))
	}
	if c.DemandInterval.D() <= 0 || c.UsageInterval.D() <= 0 || c.MaxWait.D() <= 0 {
		errs = append(errs, errors.New("intervals and maxWait must be positive"))
	}
	if c.RunnerImage == "" {
		errs = append(errs, errors.New("runnerImage is empty"))
	}
	if c.KubeletURL == "" {
		errs = append(errs, errors.New("kubeletUrl is empty"))
	}
	if c.AppArmorProfile != "" && c.AppArmorProfile != RunnerAppArmorProfile {
		errs = append(errs, fmt.Errorf("appArmorProfile %q must be empty or %q", c.AppArmorProfile, RunnerAppArmorProfile))
	}
	if c.Namespace == "" || c.TokenFile == "" {
		errs = append(errs, errors.New("namespace and tokenFile must be set"))
	}
	return errors.Join(errs...)
}

// Capacity returns the settings in the shape the capacity package wants.
func (c Config) Capacity() capacity.Config {
	cc := capacity.DefaultConfig()
	cc.Min, cc.Max = c.CapacityMin, c.HardMax
	cc.MemAvailableMinPercent, cc.CPUMaxPercent, cc.Step = c.MemAvailableMinPercent, c.CPUMaxPercent, c.CapacityStep
	// Three consecutive missed readings count as a failed reading.
	cc.MaxAge = 3 * c.UsageInterval.D()
	return cc
}

// RepoCaps returns every repo's slot cap: its RepoMax entry, else PerRepoMax.
func (c Config) RepoCaps() map[string]int {
	caps := make(map[string]int, len(c.Repos))
	for _, r := range c.Repos {
		caps[r] = c.PerRepoMax
		if n, ok := c.RepoMax[r]; ok {
			caps[r] = n
		}
	}
	return caps
}

// ReadToken reads the GitHub token from a file and trims whitespace.
func ReadToken(path string) (string, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		// os.PathError carries only the path, never contents.
		return "", fmt.Errorf("read token: %w", err)
	}
	t := strings.TrimSpace(string(b))
	if t == "" {
		return "", fmt.Errorf("token file %s is empty", path)
	}
	return t, nil
}
