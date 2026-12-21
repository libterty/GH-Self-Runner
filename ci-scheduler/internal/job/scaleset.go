package job

import (
	"regexp"
	"strings"
)

var nameChars = regexp.MustCompile(`[^a-z0-9]+`)

// Kinds of scale set every repo has, one per priority class.
const (
	KindPush = "push"
	KindPR   = "pr"
)

// ScaleSetName returns the scale set name for a repo (owner/name) and kind. It
// is also the runs-on label the workflows use, so the listener and the reconcile
// must agree on it.
func ScaleSetName(prefix, repo, kind string) string {
	_, name, _ := strings.Cut(repo, "/")
	name = strings.Trim(nameChars.ReplaceAllString(strings.ToLower(name), "-"), "-")
	return prefix + name + "-" + kind
}
