"""測試共用工具：repo 路徑。

之後搬進來的測試需要讀 YAML、走訪 playbook 的 task、render 模板時，再把對應的函式加進來。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
