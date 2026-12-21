"""ci-scheduler/ (the CI runner's listener and reconcile, in Go) is wired into make check and make
doctor."""

from __future__ import annotations

import re

from helpers import ROOT as REPO_ROOT

MAKEFILE = REPO_ROOT / "Makefile"
GO_MOD = REPO_ROOT / "ci-scheduler" / "go.mod"


def _target_line(name: str) -> str:
    match = re.search(rf"^{name}:(.*)$", MAKEFILE.read_text(encoding="utf-8"), re.MULTILINE)
    assert match, f"the Makefile has no {name} target"
    return match.group(1)


def test_make_check_runs_the_go_checks() -> None:
    assert "go-check" in _target_line("check").split()


def test_go_check_formats_vets_and_tests_with_the_race_detector() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    recipe = text.split("\ngo-check:\n", 1)[1].split("\n\n", 1)[0]
    assert "gofmt -l" in recipe
    assert "go vet ./..." in recipe
    # With cgo, pass -race; without a C compiler (self-hosted runner) run without -race and print
    # the reason
    assert 'if [ "$$(go env CGO_ENABLED)" = 1 ]; then' in recipe
    assert "go test -race ./...;" in recipe
    assert "go test ./...;" in recipe


def test_the_module_lives_in_this_repo() -> None:
    first = GO_MOD.read_text(encoding="utf-8").splitlines()[0]
    assert first == "module github.com/libterty/GH-Self-Runner/ci-scheduler"


def test_doctor_checks_for_go() -> None:
    doctor = (REPO_ROOT / "scripts" / "doctor.sh").read_text(encoding="utf-8")
    assert re.search(r"^check required go ", doctor, re.MULTILINE)
