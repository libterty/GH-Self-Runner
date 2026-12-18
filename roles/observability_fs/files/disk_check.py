#!/usr/bin/env python3
"""觀測元件安裝前的磁碟檢查（唯讀）：local-path 目錄所在檔案系統的剩餘空間夠不夠。

Loki 只有保留多久的限制，沒有大小上限，資料跟 containerd 的映像、
另一個服務放在同一顆磁碟。磁碟滿了會 DiskPressure 驅逐 Pod，映像也可能被 GC；
我們的映像是 imagePullPolicy: Never，被清掉就起不來。
所以安裝前先確認有足夠的空間。
判斷在 evaluate()（純函式，tests/test_observability_fs.py 直接 import 測）。
目錄還不存在時量最近的、存在的上層目錄（同一個檔案系統）。不建立任何東西。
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
    """一般使用者能用的剩餘空間（f_bavail，不含 root 保留區），單位 GiB。"""
    stat = os.statvfs(path)
    return stat.f_bavail * stat.f_frsize / GIB


def evaluate(free: dict[str, float], min_free_gb: float) -> list[Finding]:
    return [
        {
            "path": path,
            "free_gb": round(value, 1),
            "message": (
                f"{path} 所在的檔案系統只剩 {value:.1f} GB，"
                f"低於 lgtm_min_free_gb（{min_free_gb:g} GB）。"
                "Loki 與 Grafana 的資料會長在這顆磁碟上，"
                "跟 containerd 的映像與同一台主機上的其他服務共用；"
                "磁碟滿了會觸發 DiskPressure 驅逐 Pod，映像也可能被 GC，"
                "而映像是 imagePullPolicy: Never，被清掉就起不來。"
                "請先清出空間、換到有空間的路徑，"
                "或確認空間夠之後在 inventory 調低 lgtm_min_free_gb。"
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
