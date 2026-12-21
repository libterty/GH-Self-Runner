package event_test

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/event"
)

var fixed = time.Date(2026, 12, 14, 8, 30, 0, 0, time.FixedZone("x", 8*3600))

func newEmitter(buf *bytes.Buffer, secrets ...string) *event.Emitter {
	return event.New(buf, func() time.Time { return fixed }, secrets...)
}

func decode(t *testing.T, line string) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal([]byte(line), &m); err != nil {
		t.Fatalf("not JSON: %q: %v", line, err)
	}
	return m
}

func TestEmitWritesOneJSONLineWithEventAndUTCTimestamp(t *testing.T) {
	var buf bytes.Buffer
	newEmitter(&buf).Emit("queue_sample", map[string]any{"repo": "o/r", "queue_seconds": 12})

	out := buf.String()
	if !strings.HasSuffix(out, "\n") || strings.Count(out, "\n") != 1 {
		t.Fatalf("want exactly one line, got %q", out)
	}
	m := decode(t, out)
	if m["event"] != "queue_sample" || m["repo"] != "o/r" || m["queue_seconds"] != float64(12) {
		t.Fatalf("unexpected fields: %v", m)
	}
	if m["ts"] != "2026-12-14T00:30:00Z" {
		t.Fatalf("ts must be RFC3339 UTC, got %v", m["ts"])
	}
}

func TestEmitDoesNotLetFieldsOverrideEventOrTs(t *testing.T) {
	var buf bytes.Buffer
	newEmitter(&buf).Emit("a", map[string]any{"event": "evil", "ts": "yesterday"})
	m := decode(t, buf.String())
	if m["event"] != "a" || m["ts"] == "yesterday" {
		t.Fatalf("reserved keys overridden: %v", m)
	}
}

func TestEmitDoesNotMutateCallerMap(t *testing.T) {
	var buf bytes.Buffer
	in := map[string]any{"k": "v"}
	newEmitter(&buf).Emit("a", in)
	if len(in) != 1 {
		t.Fatalf("caller map mutated: %v", in)
	}
}

func TestEmitRedactsWholeStringContainingToken(t *testing.T) {
	var buf bytes.Buffer
	newEmitter(&buf, "ghp_SECRET").Emit("x", map[string]any{
		"err": "Authorization: Bearer ghp_SECRET failed", "ok": "fine", "n": 3,
	})
	out := buf.String()
	if strings.Contains(out, "ghp_SECRET") {
		t.Fatalf("token leaked: %s", out)
	}
	m := decode(t, out)
	if m["err"] != "[redacted]" || m["ok"] != "fine" || m["n"] != float64(3) {
		t.Fatalf("unexpected: %v", m)
	}
}

func TestEmptySecretIsIgnored(t *testing.T) {
	var buf bytes.Buffer
	newEmitter(&buf, "").Emit("x", map[string]any{"a": "b"})
	if decode(t, buf.String())["a"] != "b" {
		t.Fatal("empty secret must not redact everything")
	}
}

func TestRedactHelper(t *testing.T) {
	e := newEmitter(&bytes.Buffer{}, "tok")
	if e.Redact("a tok b") != "[redacted]" || e.Redact("clean") != "clean" {
		t.Fatal("Redact misbehaves")
	}
}
