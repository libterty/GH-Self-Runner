package kube

import (
	"crypto/sha256"
	"encoding/hex"
	"strings"
	"unicode"
)

const (
	maxLabelValue = 63
	// maxMetadataValue bounds job metadata in env vars and annotations. Git refs
	// and repository names are attacker-influenced, so they never go in unbounded.
	maxMetadataValue = 256
)

// sanitizeLabelValue turns arbitrary text into a valid label value made of
// [a-z0-9.-], at most 63 characters, starting and ending with an alphanumeric.
// Input that cannot be represented that way (empty, too long, or nothing
// survives) becomes "sha256-<hex>" so different inputs stay distinguishable.
func sanitizeLabelValue(s string) string {
	var b strings.Builder
	for _, r := range strings.ToLower(s) {
		switch {
		case r >= 'a' && r <= 'z', r >= '0' && r <= '9', r == '.', r == '-':
			b.WriteRune(r)
		default:
			b.WriteByte('-')
		}
	}
	out := strings.TrimFunc(b.String(), func(r rune) bool { return r == '.' || r == '-' })
	if out == "" || len(out) > maxLabelValue {
		sum := sha256.Sum256([]byte(s))
		return "sha256-" + hex.EncodeToString(sum[:])[:32]
	}
	return out
}

// cleanMetadata makes job metadata safe for an env var or annotation value:
// control characters become spaces, the length is capped, and "$(" is escaped
// as "$$(" because Kubernetes expands $(VAR) references in env values, which
// would otherwise let a ref name pull in another variable.
func cleanMetadata(s string) string {
	s = strings.Map(func(r rune) rune {
		if unicode.IsControl(r) {
			return ' '
		}
		return r
	}, s)
	if len(s) > maxMetadataValue {
		s = strings.ToValidUTF8(s[:maxMetadataValue], "")
	}
	return strings.ReplaceAll(s, "$(", "$$(")
}
