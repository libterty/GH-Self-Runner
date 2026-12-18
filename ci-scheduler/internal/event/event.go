// Package event prints the one-JSON-object-per-line events that Alloy ships to
// Loki. Every event carries "event" and "ts"; any string value that contains a
// secret is replaced as a whole so a token can never reach stdout.
package event

import (
	"encoding/json"
	"io"
	"strings"
	"sync"
	"time"
)

const redacted = "[redacted]"

// Emitter writes events to a writer. It is safe for concurrent use.
type Emitter struct {
	mu      sync.Mutex
	w       io.Writer
	now     func() time.Time
	secrets []string
}

// New returns an Emitter. Empty secrets are ignored.
func New(w io.Writer, now func() time.Time, secrets ...string) *Emitter {
	kept := make([]string, 0, len(secrets))
	for _, s := range secrets {
		if s != "" {
			kept = append(kept, s)
		}
	}
	return &Emitter{w: w, now: now, secrets: kept}
}

// Redact returns "[redacted]" if s contains any secret, otherwise s.
func (e *Emitter) Redact(s string) string {
	for _, sec := range e.secrets {
		if strings.Contains(s, sec) {
			return redacted
		}
	}
	return s
}

// Emit prints one event line. fields is not modified; "event" and "ts" in
// fields are ignored.
func (e *Emitter) Emit(name string, fields map[string]any) {
	out := make(map[string]any, len(fields)+2)
	for k, v := range fields {
		if s, ok := v.(string); ok {
			v = e.Redact(s)
		}
		out[k] = v
	}
	out["event"] = name
	out["ts"] = e.now().UTC().Format(time.RFC3339)

	line, err := json.Marshal(out)
	if err != nil {
		// Only unmarshalable values can fail; fall back to a bare event so the
		// line is never silently dropped.
		line, _ = json.Marshal(map[string]any{"event": name, "ts": out["ts"], "emit_error": redacted})
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	_, _ = e.w.Write(append(line, '\n'))
}
