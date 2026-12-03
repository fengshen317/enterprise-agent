"""在 Browser Use 已连接的指定标签页执行受控页面步骤。"""

from __future__ import annotations

import json
import sys
from importlib import import_module
from pathlib import Path

_STEP_JS = (
    Path(__file__).with_name("page_step.js").read_text(encoding="utf-8").replace("export function", "function", 1)
)


def main() -> None:
    """工作进程只接受目标标签 ID、预期 URL 和固定动作的数据。"""
    payload = json.load(sys.stdin)
    target = payload["target_id"]
    arguments = json.dumps([payload["url"], payload["step"]], ensure_ascii=True)
    result = import_module("browser_harness.helpers").js(f"({_STEP_JS.strip()})(...{arguments})", target_id=target)
    json.dump(result, sys.stdout, ensure_ascii=True)


if __name__ == "__main__":
    main()
