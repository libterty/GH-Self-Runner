package controller

import (
	"io"
	"log/slog"
	"time"
)

// NewLogger returns a logger that writes one JSON object per line with the
// event name in "event" and an RFC3339 UTC "ts". Callers must never pass a
// PAT or JIT config as an attribute.
func NewLogger(w io.Writer) *slog.Logger {
	return slog.New(slog.NewJSONHandler(w, &slog.HandlerOptions{
		ReplaceAttr: func(groups []string, a slog.Attr) slog.Attr {
			if len(groups) > 0 {
				return a
			}
			switch a.Key {
			case slog.TimeKey:
				return slog.String("ts", a.Value.Time().UTC().Format(time.RFC3339))
			case slog.MessageKey:
				return slog.String("event", a.Value.String())
			case slog.LevelKey:
				return slog.Attr{}
			}
			return a
		},
	}))
}
