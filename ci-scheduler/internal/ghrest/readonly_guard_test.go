package ghrest_test

import (
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The reconcile CronJob holds a PAT with Actions read access only, and the
// module must never grow a way to write to GitHub Actions. These checks fail
// the build when a write endpoint or a non-GET method shows up in production
// code, so adding one takes a deliberate edit of this guard.

const moduleRoot = "../.."

var writeEndpoints = []string{"/dispatches", "/cancel", "/force-cancel", "/rerun"}

var writeMethods = []string{
	"http.MethodPost", "http.MethodPut", "http.MethodPatch", "http.MethodDelete",
	`"POST"`, `"PUT"`, `"PATCH"`, `"DELETE"`,
}

func productionGoFiles(t *testing.T, root string) []string {
	t.Helper()
	var files []string
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() && path != root && (d.Name() == "vendor" || strings.HasPrefix(d.Name(), ".")) {
			return filepath.SkipDir
		}
		if !d.IsDir() && strings.HasSuffix(path, ".go") && !strings.HasSuffix(path, "_test.go") {
			files = append(files, path)
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(files) == 0 {
		t.Fatalf("no production Go files found under %s; the guard would pass on nothing", root)
	}
	return files
}

func findBanned(t *testing.T, files []string, banned []string) []string {
	t.Helper()
	var hits []string
	for _, f := range files {
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		for _, s := range banned {
			if strings.Contains(string(b), s) {
				hits = append(hits, f+": "+s)
			}
		}
	}
	return hits
}

func TestModuleNamesNoActionsWriteEndpoint(t *testing.T) {
	files := productionGoFiles(t, moduleRoot)
	if hits := findBanned(t, files, writeEndpoints); len(hits) > 0 {
		t.Fatalf("write endpoints in production code:\n%s", strings.Join(hits, "\n"))
	}
}

func TestGhrestUsesOnlyGET(t *testing.T) {
	files := productionGoFiles(t, ".")
	if hits := findBanned(t, files, writeMethods); len(hits) > 0 {
		t.Fatalf("non-GET HTTP methods in ghrest:\n%s", strings.Join(hits, "\n"))
	}
}
