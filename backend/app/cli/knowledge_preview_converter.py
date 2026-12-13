"""无网络、无业务凭据的 Office 转换进程。"""

import argparse
import logging
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import UUID

OFFICE_SUFFIXES = frozenset({".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"})
LEGACY_TARGETS = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx"}
MAX_PREVIEW_BYTES = 32 * 1024 * 1024
CONVERSION_SECONDS = 60
LOG = logging.getLogger(__name__)


def convert(job: Path, command: str) -> None:
    """在临时用户配置内调用 Office，通过原子重命名发布 PDF 或解析专用的 OOXML 副本。"""
    try:
        (job / "ready").rename(job / "running")
    except FileNotFoundError:
        return
    try:
        source = next(item for item in job.iterdir() if item.stem == "source" and item.suffix in OFFICE_SUFFIXES)
        target = LEGACY_TARGETS[source.suffix] if (job / "index").exists() else "pdf"
        with tempfile.TemporaryDirectory(prefix="sequence-office-") as temporary:
            location = Path(temporary)
            profile = location / "profile"
            user_profile = profile / "user"
            user_profile.mkdir(parents=True)
            (user_profile / "registrymodifications.xcu").write_text(
                '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
                '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
                '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
                '</item></oor:items>', encoding="utf-8",
            )
            subprocess.run(
                [
                    command, f"-env:UserInstallation={profile.as_uri()}",
                    "--headless", "--norestore", "--nodefault", "--nofirststartwizard",
                    "--convert-to", target, "--outdir", str(location), str(source),
                ],
                cwd=location, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=CONVERSION_SECONDS,
            )
            rendered = location / f"source.{target}"
            if rendered.stat().st_size > MAX_PREVIEW_BYTES:
                raise ValueError("预览件过大")
            with rendered.open("rb") as stream:
                signature = b"%PDF-" if target == "pdf" else b"PK\x03\x04"
                if stream.read(len(signature)) != signature:
                    raise ValueError("预览件格式无效")
            pending = job / "preview.tmp"
            pending.write_bytes(rendered.read_bytes())
            pending.rename(job / f"preview.{target}")
    except (OSError, KeyError, StopIteration, ValueError, subprocess.SubprocessError):
        LOG.warning("office_preview_conversion_failed %s", job.name)
        try:
            (job / "failed").touch()
        except FileNotFoundError:
            pass


def main() -> None:
    """串行领取共享卷上的任务，处理范围限于内部生成的 UUID 目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool", type=Path, default=Path("/run/knowledge-preview"))
    parser.add_argument("--soffice", default="/usr/bin/soffice")
    config = parser.parse_args()
    while True:
        for marker in sorted(config.spool.glob("*/ready")):
            try:
                UUID(marker.parent.name)
            except ValueError:
                continue
            convert(marker.parent, config.soffice)
        time.sleep(0.5)


if __name__ == "__main__":
    main()
