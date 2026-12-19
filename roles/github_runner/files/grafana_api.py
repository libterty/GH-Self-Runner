"""Call Grafana's API from inside Grafana's alerts sidecar container when the pool is removed.

Usage (Ansible sends this file over stdin with
`kubectl exec --stdin ... -- python3 - <command> <args>`):
  alert-rules-gone <uid>[,<uid>...]   every rule must be gone (404)
  dashboard-gone <uid>                the dashboard must be gone (404)
  delete-empty-folder <title>         find the folder by title and delete it only if it is empty;
                                      not found counts as done

Why it runs in the container: the monitoring NetworkPolicy only accepts same-namespace
connections, the Grafana image is distroless (no shell or curl), and the k8s-sidecar image has
Python. Credentials come from the container's own environment variables REQ_USERNAME and
REQ_PASSWORD (the observability values set them on this sidecar from the admin Secret), so they
never pass through Ansible and no output prints them. Standard library only.

Exit codes: 0 done; 1 not yet (a rule or the dashboard still exists, the caller retries);
2 error (unreachable, unexpected status code, bad arguments, no uid given); 3 the folder still
has contents and was kept.
"""

import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

OK, WAITING, ERROR, NOT_EMPTY = 0, 1, 2, 3
TIMEOUT_SECONDS = 15


class ApiError(Exception):
    """An unexpected HTTP status code, or Grafana is unreachable."""


def _call(method, path):
    """Return (status code, parsed JSON or None).

    404 is returned as is; other HTTP errors and connection failures raise ApiError.
    """
    base = os.environ.get("GRAFANA_URL", "http://localhost:3000")
    login = "{}:{}".format(os.environ["REQ_USERNAME"], os.environ["REQ_PASSWORD"])
    request = urllib.request.Request(
        base + path,
        method=method,
        headers={"Authorization": "Basic " + base64.b64encode(login.encode()).decode()},
    )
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


def alert_rules_gone(args):
    uids = _split(args)
    if not uids:
        # With no uid nothing was checked, which must not count as "everything confirmed"
        print("No uid given")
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


def delete_empty_folder(args):
    titles = _split(args)
    if len(titles) != 1:
        print("Exactly one folder title is required")
        return ERROR
    title = titles[0]
    folders = _list("/api/folders?limit=1000")
    matches = [folder for folder in folders if folder.get("title") == title]
    if not matches:
        print(f"Folder {title} is already gone")
        return OK
    uid = matches[0]["uid"]
    contents = _contents(uid)
    if contents:
        print(
            "Folder {} still has {} items and was kept: {}".format(
                title, len(contents), "; ".join(contents)
            )
        )
        return NOT_EMPTY
    # No forceDeleteRules: Grafana itself also refuses when the folder still has alert rules
    _call("DELETE", "/api/folders/" + urllib.parse.quote(uid))
    print(f"Folder {title} deleted")
    return OK


COMMANDS = {
    "alert-rules-gone": alert_rules_gone,
    "dashboard-gone": dashboard_gone,
    "delete-empty-folder": delete_empty_folder,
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
