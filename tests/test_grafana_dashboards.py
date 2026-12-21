"""Grafana dashboards: the JSON in the repo, and the values for the grafana chart's dashboard
sidecar and provider.

The JSON is in roles/github_runner/files/ and the github_runner role puts it into ConfigMaps (tests
for the template and the removal flow are in
test_ci_grafana.py); the sidecar settings on the Grafana side are in roles/observability_fs.
The spec is docs/spec/observability.md#grafana-dashboard-and-alert-sidecars.
Templates and conditions are evaluated with jinja2 for real, without running Ansible or touching a
cluster.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from ci_events import contract_violations, events_in
from helpers import ROLES, group_vars, render_template

DASHBOARDS = ROLES / "github_runner" / "files"
# Dashboard uid: only the shared pool's one
UIDS = {"ci-runner"}
# Grafana has just one datasource, Loki (no Mimir or Tempo)
DATASOURCE_UIDS = {"loki"}
# Panels that query no data: they have no target, hence no datasource
NO_QUERY_PANELS = {"text", "row", "alertlist"}
# client-side apply stores the whole object in the last-applied annotation, and the total annotation
# size limit is 256 KiB
MAX_DASHBOARD_BYTES = 200_000


def _files() -> list[Path]:
    return sorted(DASHBOARDS.glob("*-dashboard.json"))


def _uids() -> list[str]:
    return [_load(p)["uid"] for p in _files()]


def _load(path: Path) -> dict[str, Any]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), path.name
    return loaded


def _variables(**overrides: Any) -> dict[str, Any]:
    variables = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
    }
    variables.update(overrides)
    return variables


def _panels(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    """All panels, including those collapsed inside a row."""
    found = []
    for panel in dashboard.get("panels", []):
        found.append(panel)
        found.extend(panel.get("panels", []))
    return found


# ---------------------------------------------------------------------------
# How each JSON is written
# ---------------------------------------------------------------------------


def test_every_dashboard_parses_and_its_uid_is_the_expected_one() -> None:
    files = _files()
    print(f"dashboard files: {len(files)}")
    assert [p.name for p in files] == ["ci-runner-dashboard.json"]
    assert set(_uids()) == UIDS


def test_every_dashboard_is_read_only_and_has_no_fixed_id() -> None:
    for path in _files():
        dashboard = _load(path)
        assert dashboard["id"] is None, path.name
        assert dashboard["editable"] is False, path.name
        assert dashboard["schemaVersion"] == 42, path.name
        assert dashboard["title"], path.name


def test_every_panel_is_described_has_a_position_and_a_unique_id() -> None:
    checked = 0
    for path in _files():
        panels = [p for p in _panels(_load(path)) if p["type"] != "row"]
        ids = [p["id"] for p in panels]
        assert len(ids) == len(set(ids)), path.name
        for panel in panels:
            assert panel["title"], (path.name, panel)
            # A text panel is itself the explanation, so it gets no separate description
            if panel["type"] != "text":
                assert panel["description"], (path.name, panel["title"])
            assert set(panel["gridPos"]) == {"h", "w", "x", "y"}, (path.name, panel["title"])
            checked += 1
    print(f"checked {checked} panels")
    assert checked >= 6


def test_no_dashboard_carries_import_placeholders() -> None:
    """`${DS_...}` and `__inputs` are for the import wizard, and provisioning does not substitute
    them."""
    for path in _files():
        text = path.read_text(encoding="utf-8")
        assert "${DS_" not in text, path.name
        assert "__inputs" not in _load(path), path.name


def test_every_query_names_the_loki_datasource() -> None:
    checked = 0
    for path in _files():
        for panel in _panels(_load(path)):
            if panel["type"] in NO_QUERY_PANELS:
                assert not panel.get("targets"), (path.name, panel.get("title"))
                continue
            assert set(panel["datasource"]) >= {"type", "uid"}, (path.name, panel["title"])
            assert panel["datasource"]["uid"] in DATASOURCE_UIDS, (path.name, panel["title"])
            assert panel["targets"], (path.name, panel["title"])
            for target in panel["targets"]:
                assert target["datasource"]["uid"] in DATASOURCE_UIDS, (path.name, panel["title"])
                assert "type" in target["datasource"], (path.name, panel["title"])
                checked += 1
        for variable in _load(path).get("templating", {}).get("list", []):
            if variable["type"] == "query":
                assert variable["datasource"]["uid"] in DATASOURCE_UIDS, (path.name, variable)
                checked += 1
    print(f"checked {checked} queries")
    assert checked >= 5


def test_the_datasource_uids_are_the_ones_grafana_provisions() -> None:
    values = yaml.safe_load(render_template("observability_fs", "grafana.yaml.j2", **_variables()))
    provisioned = {d["uid"] for d in values["datasources"]["datasources.yaml"]["datasources"]}
    assert provisioned == DATASOURCE_UIDS


def test_every_dashboard_fits_in_a_client_side_apply() -> None:
    for path in _files():
        assert path.stat().st_size < MAX_DASHBOARD_BYTES, path.name


# ---------------------------------------------------------------------------
# grafana values: the dashboard sidecar and its provider (the content is put into ConfigMaps by
# github_runner)
# ---------------------------------------------------------------------------


def _values(**overrides: Any) -> dict[str, Any]:
    rendered = render_template("observability_fs", "grafana.yaml.j2", **_variables(**overrides))
    loaded = yaml.safe_load(rendered)
    assert isinstance(loaded, dict)
    return loaded


def test_the_dashboard_sidecar_has_one_provider_and_ui_saves_are_refused() -> None:
    sidecar = _values()["sidecar"]["dashboards"]
    provider = sidecar["provider"]
    # Keep the provider name from the earlier values: on upgrade Grafana recognizes the same
    # provider and leaves no orphan dashboard
    assert provider["name"] == "gh-self-runner"
    assert provider["type"] == "file"
    # Do not hardcode the folder: if hardcoded, the provider recreates it on every rescan and it
    # cannot be deleted after the shared pool is removed
    # (measured on local on 2026-12-18).
    # The folder is decided by each ConfigMap's annotation, and the directory structure is the
    # folder
    assert "folder" not in provider
    assert sidecar["folderAnnotation"] == group_vars("lgtm.yml")["lgtm_grafana_folder_annotation"]
    assert provider["allowUiUpdates"] is False
    # Grafana deletes the dashboard when the file disappears: removing the shared pool relies on
    # this (setting it to true leaves a dashboard that cannot be deleted)
    assert provider["disableDelete"] is False
    assert provider["foldersFromFilesStructure"] is True
    assert sidecar["enabled"] is True
    assert sidecar["label"] == group_vars("lgtm.yml")["lgtm_grafana_dashboard_label"]
    assert sidecar["labelValue"] == "true"
    assert sidecar["resource"] == "configmap"


def test_the_values_hold_no_dashboard_json_and_no_names_of_configmaps() -> None:
    rendered = render_template("observability_fs", "grafana.yaml.j2", **_variables())
    for path in _files():
        assert _load(path)["title"] not in rendered, path.name
    for word in ('"panels"', "panels:", '"templating"', "schemaVersion", "grafana-dashboard-"):
        assert word not in rendered, word
    print(f"values length: {len(rendered)} characters")
    assert len(rendered) < 6000


# ---------------------------------------------------------------------------
# docs/spec/observability.md#ci-alerts-and-dashboard: ci-runner
# ---------------------------------------------------------------------------

CI_RUNNER = DASHBOARDS / "ci-runner-dashboard.json"


def _ci_runner() -> dict[str, Any]:
    return _load(CI_RUNNER)


def _loki_exprs() -> list[str]:
    return [str(t["expr"]) for p in _panels(_ci_runner()) for t in p.get("targets", [])]


def test_ci_runner_dashboard_has_its_uid_and_only_queries_loki() -> None:
    dashboard = _ci_runner()
    assert dashboard["uid"] == "ci-runner"
    text = CI_RUNNER.read_text(encoding="utf-8")
    for uid in ("mimir", "tempo"):
        assert f'"uid": "{uid}"' not in text, uid
    for panel in _panels(dashboard):
        if panel["type"] in NO_QUERY_PANELS:
            continue
        assert panel["datasource"] == {"type": "loki", "uid": "loki"}, panel["title"]


RECONCILE_EVENTS = {
    "job_queue_time",
    "job_cancelled_before_start",
    "reconcile_gap",
    "reconcile_cycle",
}
NEW_PANELS = {
    "Scale sets polling",
    "Pool faults",
    "Listener restarts and reconcile gaps",
}
REMOVED_PANELS = {"Probe success rate", "Probe queue_seconds", "Probe failures (by result)"}


def test_ci_runner_dashboard_queries_stay_inside_the_event_contract() -> None:
    exprs = _loki_exprs()
    assert len(exprs) >= 4
    used: set[str] = set()
    for expr in exprs:
        assert contract_violations(expr) == [], expr
        assert '{namespace="ci-runners"' in expr, expr
        # Events are read only from the container that prints them (reconcile or listener); a
        # runner Pod's job output cannot forge them
        source = "reconcile" if events_in(expr) <= RECONCILE_EVENTS else "listener"
        assert f'container="{source}"' in expr, expr
        used |= events_in(expr)
    assert used == {
        "job_queue_time",
        "job_cancelled_before_start",
        "reconcile_gap",
        "repo_slots",
        "slot_repo_capped",
        "poll_ok",
        "job_start_overdue",
        "pod_retries_exhausted",
        "pod_create_failed",
        "pod_failed_reclaimed",
        "pod_pending_reclaimed",
        "listener_start",
    }


def test_no_dashboard_query_references_a_probe_event_or_container() -> None:
    for expr in _loki_exprs():
        assert "probe" not in expr, expr
    text = CI_RUNNER.read_text(encoding="utf-8")
    assert "probe_" not in text
    assert 'container=\\"probe\\"' not in text
    titles = {p["title"] for p in _panels(_ci_runner())}
    assert not titles & REMOVED_PANELS
    assert "probe" not in _ci_runner()["description"].lower()


def test_the_new_panels_exist_and_show_the_pool_side_events() -> None:
    panels = {p["title"]: p for p in _panels(_ci_runner())}
    assert panels.keys() >= NEW_PANELS
    exprs = {t: [str(x["expr"]) for x in panels[t]["targets"]] for t in NEW_PANELS}
    (polling,) = exprs["Scale sets polling"]
    assert 'event="poll_ok"' in polling and "by (scale_set)" in polling
    faults = " ".join(exprs["Pool faults"])
    for event in (
        "job_start_overdue",
        "pod_retries_exhausted",
        "pod_create_failed",
        "pod_failed_reclaimed",
        "pod_pending_reclaimed",
    ):
        assert f'event="{event}"' in faults, event
    assert all("by (scale_set" in e for e in exprs["Pool faults"])
    restarts = " ".join(exprs["Listener restarts and reconcile gaps"])
    assert 'event="listener_start"' in restarts
    assert 'event="reconcile_gap"' in restarts and "by (repo)" in restarts


def test_queue_time_panels_read_the_reconcile_container() -> None:
    reconcile_events = {"job_queue_time", "job_cancelled_before_start", "reconcile_gap"}
    queue = [e for e in _loki_exprs() if events_in(e) & reconcile_events]
    assert len(queue) >= 5
    for expr in queue:
        assert 'container="reconcile"' in expr, expr


def test_ci_runner_dashboard_has_the_views_the_spec_lists() -> None:
    panels = [p for p in _panels(_ci_runner()) if p["type"] != "row"]
    exprs = {p["title"]: " ".join(str(t["expr"]) for t in p.get("targets", [])) for p in panels}
    queue = [e for e in exprs.values() if "job_queue_time" in e]
    assert queue
    assert all("event_type" in e and "priority" in e for e in queue)
    assert any("job_cancelled_before_start" in e for e in exprs.values())
    assert [p for p in panels if p["type"] == "alertlist"], "no alert list panel"


def test_ci_runner_dashboard_shows_the_slots_of_every_repo() -> None:
    """Per repo: usage and the number of times a slot was not granted because of the cap.
    The listener's events are read only from the listener container: the runner Pod's stdout is the
    job's output and can be forged."""
    exprs = _loki_exprs()
    slots = [e for e in exprs if 'event="repo_slots"' in e]
    capped = [e for e in exprs if 'event="slot_repo_capped"' in e]
    assert any("unwrap held" in e for e in slots) and any("unwrap cap" in e for e in slots)
    assert capped
    for expr in slots + capped:
        assert 'container="listener"' in expr and "by (repo)" in expr, expr


def _is_seconds(expr: str) -> bool:
    return "unwrap queue_seconds" in expr


def test_only_queue_time_values_are_drawn_in_seconds() -> None:
    """A value is shown in seconds only when its query unwraps queue_seconds. Slots, caps and counts
    are plain numbers: with unit "s" a cap of 2 reads "2 s" and a held value of 1 reads "1 s"."""
    checked = 0
    for panel in _panels(_ci_runner()):
        targets = panel.get("targets", [])
        if not targets:
            continue
        default = panel.get("fieldConfig", {}).get("defaults", {}).get("unit")
        seconds = {t["refId"] for t in targets if _is_seconds(str(t["expr"]))}
        if seconds == {t["refId"] for t in targets}:
            assert default == "s", panel["title"]
        else:
            assert default != "s", panel["title"]
            overrides = {
                o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]}
                for o in panel["fieldConfig"].get("overrides", [])
                if o["matcher"]["id"] == "byName"
            }
            for ref in seconds:
                assert overrides.get(f"Value #{ref}", {}).get("unit") == "s", (panel["title"], ref)
        checked += 1
    print(f"checked the unit of {checked} panels with queries")
    assert checked >= 10
