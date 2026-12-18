// Package capacity 依節點使用率決定可以同時開幾個 runner，本身不做 I/O。
package capacity

import (
	"math"
	"time"
)

// Sample 是一次節點使用率的讀值，單位是百分比。
type Sample struct {
	// MemoryAvailablePercent 是可用記憶體佔節點記憶體容量的比例。
	MemoryAvailablePercent float64
	// CPUUsedPercent 是 CPU 用量佔節點 CPU 容量的比例。
	CPUUsedPercent float64
	// Err 不是 nil 代表讀不到，其他欄位不看。
	Err error
	At  time.Time
}

// Config 是可調的值。預設值是暫定的，依實測再調
// （docs/spec/ci-runner.md〈容量跟著主機壓力伸縮〉）。
type Config struct {
	Min int
	// Max 是硬上限：任何時候最多同時跑幾個 runner。來自 listener 的設定
	// （github_runner_max_runners）；ci-runners 的 ResourceQuota 依它計算，validate.yml 檢查放得下。
	Max int
	// MemAvailableMinPercent：可用記憶體低於這個比例就直接降到 Min。
	MemAvailableMinPercent float64
	// CPUMaxPercent：CPU 使用率高於這個比例就減一個 Step。
	CPUMaxPercent float64
	Step          int
	// MaxAge 是讀值多舊就當成讀不到。
	MaxAge time.Duration
}

// DefaultConfig 回傳暫定的預設值。
func DefaultConfig() Config {
	return Config{
		Min:                    2,
		MemAvailableMinPercent: 15,
		CPUMaxPercent:          80,
		Step:                   1,
		MaxAge:                 90 * time.Second, // 三次 30 秒的輪詢
	}
}

// Next 依目前的上限、最新的讀值與現在時間算出新的上限，結果一定在 [min(Min, Max), Max] 之間。
func Next(current int, s Sample, cfg Config, now time.Time) int {
	hi := cfg.Max
	lo := min(cfg.Min, hi)
	clamp := func(n int) int { return max(lo, min(n, hi)) }

	if s.Err != nil || now.Sub(s.At) > cfg.MaxAge || !finite(s.MemoryAvailablePercent) || !finite(s.CPUUsedPercent) {
		return lo
	}
	switch {
	case s.MemoryAvailablePercent < cfg.MemAvailableMinPercent:
		return lo
	case s.CPUUsedPercent > cfg.CPUMaxPercent:
		return clamp(current - cfg.Step)
	default:
		return clamp(current + cfg.Step)
	}
}

func finite(f float64) bool { return !math.IsNaN(f) && !math.IsInf(f, 0) }
