#!/usr/bin/env python3
"""Disk check before installing the observability stack (read-only).

Does the filesystem holding the local-path directory have enough free space?
Loki only limits how long data is kept and has no size cap; its data shares a disk with
containerd's images and another service. A full disk triggers DiskPressure and evicts Pods,
and images may also be garbage-collected; our images use imagePullPolicy: Never, so once
removed they cannot start. So check for enough space before installing.
The decision is in evaluate() (a pure function, imported directly by
tests/test_observability_fs.py).
If the directory does not exist yet, measure the nearest existing parent directory (the same
filesystem). Nothing is created.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

Finding = dict[str, Any]
GIB = 1024**3


def nearest_existing(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def free_gb(path: Path) -> float:
    """Free space available to ordinary users (f_bavail, excluding the root reserve), in GiB."""
    stat = os.statvfs(path)
    return stat.f_bavail * stat.f_frsize / GIB


def evaluate(free: dict[str, float], min_free_gb: float) -> list[Finding]:
    return [
        {
            "path": path,
            "free_gb": round(value, 1),
            "message": (
                f"The filesystem holding {path} has only {value:.1f} GB free, "
                f"below lgtm_min_free_gb ({min_free_gb:g} GB). "
                "Loki and Grafana data will grow on this disk, "
                "shared with containerd images and other services on the same host; "
                "a full disk triggers DiskPressure and evicts Pods, "
                "and images may also be garbage-collected, "
                "and our images use imagePullPolicy: Never, so once removed they cannot start. "
                "Free up space or switch to a path with more space, "
                "or, once you are sure there is enough, lower lgtm_min_free_gb in the inventory."
            ),
        }
        for path, value in free.items()
        if value < min_free_gb
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-free-gb", type=float, required=True)
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    free = {path: free_gb(nearest_existing(Path(path))) for path in args.paths}
    print(
        json.dumps({"free_gb": free, "fail": evaluate(free, args.min_free_gb)}, ensure_ascii=False)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
