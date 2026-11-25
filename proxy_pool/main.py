from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import Settings
from .crawler import ProxyFileCrawler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxy-pool",
        description="抓取并验证 HTTP/HTTPS 代理，将可用 IP 保存到文本文件。",
    )
    subparsers = parser.add_subparsers(dest="command")

    crawl_parser = subparsers.add_parser(
        "crawl",
        help="抓取、验证并写入可用的 IP:端口（默认命令）",
    )
    crawl_parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="输出文件，默认使用项目根目录的 proxies.txt",
    )
    crawl_parser.add_argument(
        "--replace",
        action="store_true",
        help="用本次结果覆盖文件；默认保留旧记录并合并去重",
    )

    clean_parser = subparsers.add_parser(
        "clean",
        help="重新验证文本文件并删除无效 IP",
    )
    clean_parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="待清理文件，默认使用项目根目录的 proxies.txt",
    )
    clean_parser.add_argument(
        "--no-backup",
        action="store_true",
        help="清理前不创建 proxies.txt.bak 备份",
    )

    subparsers.add_parser(
        "serve",
        help="启动兼容原有 SQLite/API 模式的本地服务",
    )
    return parser


def _configure_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


async def _crawl(settings: Settings, file_path: Path | None, replace: bool) -> int:
    crawler = ProxyFileCrawler(settings)
    result = await crawler.crawl(file_path, merge=not replace)
    print(f"文件: {result.file_path}")
    print(f"源站候选: {result.source_candidates}")
    print(f"去重后待验证: {result.unique_endpoints}")
    print(f"验证通过: {result.usable}")
    print(f"本次新增: {result.added}")
    print(f"文件当前可用总数: {result.file_entries}")
    return 0


async def _clean(
    settings: Settings, file_path: Path | None, create_backup: bool
) -> int:
    crawler = ProxyFileCrawler(settings)
    result = await crawler.clean(file_path, create_backup=create_backup)
    print(f"文件: {result.file_path}")
    print(f"清理前有效格式记录: {result.before}")
    print(f"清理后可用记录: {result.after}")
    print(f"删除记录: {result.removed}")
    print(f"格式错误行: {result.invalid_format_lines}")
    print(f"重复行: {result.duplicate_lines}")
    if result.backup_path is not None:
        print(f"备份: {result.backup_path}")
    return 0


def _serve(settings: Settings) -> int:
    import uvicorn

    from .api import create_app

    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    _configure_logging(settings)

    command = args.command or "crawl"
    try:
        if command == "crawl":
            file_path = getattr(args, "file", None)
            replace = getattr(args, "replace", False)
            return asyncio.run(_crawl(settings, file_path, replace))
        if command == "clean":
            return asyncio.run(_clean(settings, args.file, not args.no_backup))
        if command == "serve":
            return _serve(settings)
    except Exception as exc:  # noqa: BLE001 - CLI must report failures cleanly
        logging.getLogger(__name__).error("%s", exc)
        return 1
    parser.error(f"unknown command: {command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
