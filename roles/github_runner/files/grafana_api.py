"""Call Grafana's API from inside Grafana's alerts sidecar container when the pool's CI content
is deployed or removed.

Usage (Ansible sends this file over stdin with
`kubectl exec --stdin ... -- python3 - <command> <args>`):
  ensure-folder <uid> <title>         create the top folder with this fixed uid unless it exists;
                                      stop (3) when other top folders already have the title
  folder-findable <uid> <title>       Grafana's title search must return this folder and no other
                                      top folder with the title (1 while it does not yet)
  alert-rules-gone <uid>[,<uid>...]   every rule must be gone (404)
  dashboard-gone <uid>                the dashboard must be gone (404)
  delete-empty-folders <uid> <title>  delete every top folder with this uid or this title that is
                                      empty; none found counts as done

Why the folder is created first: Grafana 13.3.2 finds the folder by title for both the dashboard
provider (foldersFromFilesStructure) and the alert provisioning (its file format has no folder
uid), through a search index that lags behind a folder just created. Two lookups close together
could each create a folder, splitting the dashboard from the rules (#82).

Why it runs in the container: the monitoring NetworkPolicy only accepts same-namespace
connections, the Grafana image is distroless (no shell or curl), and the k8s-sidecar image has
Python. Credentials come from the container's own environment variables REQ_USERNAME and
REQ_PASSWORD (the observability values set them on this sidecar from the admin Secret), so they
never pass through Ansible and no output prints them. Standard library only.

Exit codes: 0 done; 1 not yet (a rule or the dashboard still exists, or the title search does
not find the folder yet; the caller retries); 2 error (unreachable, unexpected status code, bad
arguments, no uid or a malformed uid given, the fixed uid under another title); 3 a folder
still has contents and was kept, or other top folders have the title so none was created.
"""

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

OK, WAITING, ERROR, NOT_EMPTY = 0, 1, 2, 3
TIMEOUT_SECONDS = 15
# What Grafana accepts as a uid; anything else can only 404, which must not read as "gone"
UID = re.compile(r"[A-Za-z0-9_-]{1,40}")


class ApiError(Exception):
    """An unexpected HTTP status code, or Grafana is unreachable."""


def _call(method, path, payload=None):
    """Return (status code, parsed JSON or None); payload, if given, is sent as JSON.

    404 is returned as is; other HTTP errors and connection failures raise ApiError.
    """
    base = os.environ.get("GRAFANA_URL", "http://localhost:3000")
    login = "{}:{}".format(os.environ["REQ_USERNAME"], os.environ["REQ_PASSWORD"])
    headers = {"Authorization": "Basic " + base64.b64encode(login.encode()).decode()}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, body = error.code, error.read()
    except (urllib.error.URLError, OSError) as error:
        raise ApiError(f"{method} {path} unreachable: {error}") from None
    if status == 404:
        return status, None
    if not 200 <= status < 300:
        raise ApiError(f"{method} {path} returned {status}")
    try:
        return status, json.loads(body) if body else None
    except ValueError:
        raise ApiError(f"{method} {path} did not return JSON") from None


def _list(path, kind=list):
    """List query: must be 2xx and of the expected type.

    A 404 or a wrong format must not be read as "there are none of these", or a folder that
    is not empty would be deleted.
    """
    status, body = _call("GET", path)
    if status == 404 or not isinstance(body, kind):
        raise ApiError(
            f"GET {path} did not return a list (status {status}); "
            "cannot confirm the folder is empty"
        )
    return body


def _split(values):
    return [item for value in values for item in value.split(",") if item]


def _top_folders():
    """Top-level folders; nested ones are not part of a lookup by title without a parent."""
    return _list("/api/folders?limit=1000")


def _uid_and_title(args):
    if len(args) != 2 or not all(args):
        return None
    return args[0], args[1]


def ensure_folder(args):
    parsed = _uid_and_title(args)
    if parsed is None:
        print("A folder uid and a folder title are required")
        return ERROR
    uid, title = parsed
    # Checked before creating: another top folder with the title keeps the lookups by title
    # ambiguous, and creating ours next to it would only add one more
    others = [
        str(item.get("uid"))
        for item in _top_folders()
        if item.get("title") == title and item.get("uid") != uid
    ]
    if others:
        print(
            "Grafana already has {} other top folders titled {}: {}. No folder was created.".format(
                len(others), title, ", ".join(others)
            )
        )
        return NOT_EMPTY
    status, body = _call("GET", "/api/folders/" + urllib.parse.quote(uid))
    if status != 404:
        found = body.get("title") if isinstance(body, dict) else None
        if found != title:
            print(f"Folder {uid} exists with the title {found!r}, not {title!r}")
            return ERROR
        print(f"Folder {title} ({uid}) already exists")
        return OK
    _call("POST", "/api/folders", {"uid": uid, "title": title})
    print(f"Created folder {title} ({uid})")
    return OK


def folder_findable(args):
    parsed = _uid_and_title(args)
    if parsed is None:
        print("A folder uid and a folder title are required")
        return ERROR
    uid, title = parsed
    query = urllib.parse.urlencode({"type": "dash-folder", "query": title})
    hits = _list("/api/search?" + query)
    found = [
        str(hit.get("uid"))
        for hit in hits
        if hit.get("title") == title and not hit.get("folderUid")
    ]
    print(
        "The title search for {} returns {} top folders: {}".format(
            title, len(found), ", ".join(found) or "none"
        )
    )
    return OK if found == [uid] else WAITING


def alert_rules_gone(args):
    uids = _split(args)
    if not uids:
        # With no uid nothing was checked, which must not count as "everything confirmed"
        print("No uid given")
        return ERROR
    malformed = [uid for uid in uids if not UID.fullmatch(uid)]
    if malformed:
        # Such a uid always returns 404, so querying it would report a rule gone that was never
        # checked (#89)
        print("Not a rule uid: " + ", ".join(repr(uid) for uid in malformed))
        return ERROR
    remaining = []
    for uid in uids:
        status, _ = _call("GET", "/api/v1/provisioning/alert-rules/" + urllib.parse.quote(uid))
        if status != 404:
            remaining.append(uid)
    print(
        "Checked {} rules, {} still present{}".format(
            len(uids), len(remaining), ": " + ", ".join(remaining) if remaining else ""
        )
    )
    return WAITING if remaining else OK


def dashboard_gone(args):
    uids = _split(args)
    if len(uids) != 1:
        print("Exactly one dashboard uid is required")
        return ERROR
    status, _ = _call("GET", "/api/dashboards/uid/" + urllib.parse.quote(uids[0]))
    print("dashboard {} {}".format(uids[0], "is already gone" if status == 404 else "still exists"))
    return OK if status == 404 else WAITING


def _contents(uid):
    """What the folder contains: dashboards, subfolders, alert rules, library panels."""
    quoted = urllib.parse.quote(uid)
    found = []
    search = _list("/api/search?limit=5000&folderUIDs=" + quoted)
    found += [
        "{} {}".format(item.get("type", "item"), item.get("title", item.get("uid")))
        for item in search
    ]
    subfolders = _list("/api/folders?parentUid=" + quoted)
    found += ["folder {}".format(item.get("title", item.get("uid"))) for item in subfolders]
    rules = _list("/api/v1/provisioning/alert-rules")
    found += [
        "alert rule {}".format(rule.get("uid")) for rule in rules if rule.get("folderUID") == uid
    ]
    library = _list("/api/library-elements?folderFilterUIDs=" + quoted, dict)
    elements = (library.get("result") or {}).get("elements")
    if not isinstance(elements, list):
        raise ApiError(
            "GET /api/library-elements returned an unexpected format; "
            "cannot confirm the folder is empty"
        )
    found += ["library element {}".format(item.get("name", item.get("uid"))) for item in elements]
    return found


def delete_empty_folders(args):
    parsed = _uid_and_title(args)
    if parsed is None:
        print("A folder uid and a folder title are required")
        return ERROR
    uid, title = parsed
    # Every match, not the first: older versions could leave two top folders with the title
    matches = [
        item for item in _top_folders() if item.get("title") == title or item.get("uid") == uid
    ]
    if not matches:
        print(f"No folder titled {title} or with uid {uid}: nothing to delete")
        return OK
    kept = 0
    for item in matches:
        name = "{} ({})".format(item.get("title"), item.get("uid"))
        contents = _contents(item["uid"])
        if contents:
            kept += 1
            print(
                "Kept folder {}: it still has {} items: {}".format(
                    name, len(contents), "; ".join(contents)
                )
            )
            continue
        # No forceDeleteRules: Grafana itself also refuses when the folder still has alert rules
        _call("DELETE", "/api/folders/" + urllib.parse.quote(item["uid"]))
        print(f"Deleted folder {name}")
    return NOT_EMPTY if kept else OK


COMMANDS = {
    "ensure-folder": ensure_folder,
    "folder-findable": folder_findable,
    "alert-rules-gone": alert_rules_gone,
    "dashboard-gone": dashboard_gone,
    "delete-empty-folders": delete_empty_folders,
}


def main(argv):
    # The container locale may not be UTF-8, and folder titles in the output may be non-ASCII
    sys.stdout.reconfigure(encoding="utf-8")
    if not argv or argv[0] not in COMMANDS:
        print("Command must be one of: {}".format(", ".join(COMMANDS)))
        return ERROR
    try:
        return COMMANDS[argv[0]](argv[1:])
    except ApiError as error:
        print(str(error))
        return ERROR
    except KeyError as error:
        # No credentials in the environment (the chart did not set them for this sidecar):
        # name the missing variable only, never print any value
        print(f"Missing environment variable in the container: {error}")
        return ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
