"""生成随 Vue 前端发布的 Chromium 扩展安装包。"""

from argparse import ArgumentParser
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

DIRECTORY = Path(__file__).resolve().parent
DESTINATION = DIRECTORY.parent / "frontend" / "public" / "downloads" / "sequence-browser-extension.zip"
RUNNER_OVERVIEW = DIRECTORY.parent / "browser-runner" / "read_overview.js"


def package() -> bytes:
    """只打包扩展运行所需文件，固定元数据便于校验。"""
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for file in sorted(DIRECTORY.iterdir()):
            if file.name == "manifest.json" or file.suffix in {".js", ".mjs", ".css", ".html"}:
                entry = ZipInfo(file.name)
                entry.compress_type = ZIP_DEFLATED
                archive.writestr(entry, file.read_bytes().replace(b"\r\n", b"\n"))
    return buffer.getvalue()


def main() -> None:
    """构建安装包，或检查给前端发布的包是否需要刷新。"""
    parser = ArgumentParser()
    parser.add_argument("--check", action="store_true", help="检查已发布安装包是否与源码一致")
    args = parser.parse_args()
    shared = (DIRECTORY / "read-overview.mjs").read_bytes().replace(b"\r\n", b"\n")
    archive = package()
    if args.check:
        if not RUNNER_OVERVIEW.is_file() or RUNNER_OVERVIEW.read_bytes().replace(b"\r\n", b"\n") != shared:
            raise SystemExit("云端概览脚本需要从扩展同步，请运行 python browser-extension/package.py")
        if not DESTINATION.is_file() or DESTINATION.read_bytes() != archive:
            raise SystemExit("扩展安装包需要重新生成，请运行 python browser-extension/package.py")
        return
    # 两个部署单元各有构建目录，随安装包同步唯一源码。
    RUNNER_OVERVIEW.write_bytes(shared)
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    DESTINATION.write_bytes(archive)


if __name__ == "__main__":
    main()
