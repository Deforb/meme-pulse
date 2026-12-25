"""MemePulse 命令行入口：采集并生成榜单页，或离线重新渲染。"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from . import auth, heat, judge, llm, page, rules, search_terms, source, storage, uploads
from .models import Board, Post

_DB_PATH = Path("data/memepulse.sqlite3")
_PAGE_PATH = Path("index.html")
_VALID_METHODS: frozenset[str] = frozenset({"api", "rules"})


def _utc_now() -> datetime:
    """返回带 UTC 时区的当前时间，保留微秒精度。

    Returns:
        当前 UTC 时间。
    """
    return datetime.now(timezone.utc)


def _render_file(board: Board, page_path: Path, now: datetime | None = None) -> None:
    """把榜单渲染为 HTML 文件并写入磁盘。

    Args:
        board: 待渲染的榜单数据。
        page_path: 目标 HTML 路径。
        now: 页面过期判断所用的当前时间；缺省由页面模块取当前时间。
    """
    html = page.render_page(board, now=now)
    page_path.parent.mkdir(parents=True, exist_ok=True)
    page_path.write_text(html, encoding="utf-8")


def _method_label(method: str) -> str:
    """返回榜单筛选方式的中文说明。

    Args:
        method: 存储层记录的筛选方式。

    Returns:
        面向终端输出的筛选方式说明。
    """
    if method == "api":
        return "模型 API（api）"
    return "规则（rules，未调用模型）"


def _print_board_summary(board: Board, page_path: Path) -> None:
    """输出当前榜单的汇总信息。

    Args:
        board: 从数据库读取的实际榜单。
        page_path: 榜单 HTML 路径。
    """
    confirmed_count = sum(1 for candidate in board.candidates if candidate.confirmed)
    pending_count = len(board.candidates) - confirmed_count
    print(f"筛选方式: {_method_label(board.method)}")
    if board.source == "uploaders":
        print(f"讲解投稿: {board.raw_count}")
    else:
        print(f"原始条目: {board.raw_count}")
    print(f"候选总数: {len(board.candidates)}（热梗 {confirmed_count}，待确认 {pending_count}）")
    print(f"数据库: {_DB_PATH}")
    print(f"页面: {page_path}")


def _render_board(connection: sqlite3.Connection, page_path: Path) -> Board:
    """读取当前榜单并写入榜单页。

    Args:
        connection: 已初始化的 SQLite 连接。
        page_path: 榜单 HTML 输出路径。

    Returns:
        本次渲染所用的榜单数据。
    """
    board = storage.load_board(connection)
    _render_file(board, page_path)
    return board


def _print_failure_retention(board: Board, page_path: Path) -> None:
    """输出失败后保留旧榜或生成空态页的说明。

    Args:
        board: 失败后读取到的当前榜单。
        page_path: 榜单 HTML 输出路径。
    """
    if board.observed_at is None:
        print(f"尚无成功采集结果，已生成空态页面: {page_path}", file=sys.stderr)
        return
    print(f"榜单页保留上次成功结果: {page_path}", file=sys.stderr)


def _finish_existing_run(
    connection: sqlite3.Connection,
    succeeded: bool,
    page_path: Path,
) -> int:
    """处理已存在观测记录的重放，不重复调用模型或写入快照。

    Args:
        connection: 已初始化的 SQLite 连接。
        succeeded: 已有记录是否成功。
        page_path: 榜单 HTML 输出路径。

    Returns:
        进程退出码：已有成功记录为 0，已有失败记录为 1。
    """
    board = _render_board(connection, page_path)
    if not succeeded:
        print("该观测已有失败记录，本次不重复执行", file=sys.stderr)
        _print_failure_retention(board, page_path)
        return 1
    _print_board_summary(board, page_path)
    return 0


def _record_failure(
    connection: sqlite3.Connection,
    observed_at: datetime,
    error: str,
    *,
    stage: str,
    raw_count: int,
    page_path: Path,
    method: str,
    channel: str,
) -> Board:
    """记录一次失败并渲染保留的旧榜。

    Args:
        connection: 已初始化的 SQLite 连接。
        observed_at: 失败观测时间。
        error: 可读的失败原因。
        stage: 失败阶段，取值为 source 或 llm。
        raw_count: 失败前已拉取的原始条数；来源失败为 0。
        page_path: 榜单 HTML 输出路径。
        method: 本次请求使用的筛选方式。
        channel: 本次请求使用的发现渠道。

    Returns:
        失败后读取到的当前榜单。
    """
    storage.save_failure(
        connection,
        observed_at,
        error,
        stage=stage,
        method=method,
        raw_count=raw_count,
        source=channel,
    )
    return _render_board(connection, page_path)


def _print_selection(selection: uploads.Selection) -> None:
    """汇报各来源已完成的分析数量、未发现梗的投稿和梗名。

    Args:
        selection: 当前选中的投稿及其本地发现结果。
    """
    print(selection.note)
    if selection.empty_bvids:
        print("未发现梗的投稿：" + "、".join(selection.empty_bvids))
    names = "、".join(item.meme.name for item in selection.items)
    suffix = f"：{names}" if names else ""
    print(f"从 {selection.count} 条投稿发现 {len(selection.items)} 个梗{suffix}", flush=True)


def _show_saved(connection: sqlite3.Connection) -> None:
    """发现中断后展示可单独刷新热度的已保存投稿。"""
    try:
        saved = uploads.load(connection, import_exports=False)
    except (source.SourceError, OSError, sqlite3.Error):
        print("无法读取本地投稿缓存，请检查缓存文件。", file=sys.stderr)
        return
    if not saved.count:
        print("暂无已完成的投稿，请在恢复后重新运行 discover。", file=sys.stderr)
        return
    _print_selection(saved)
    print("可单独刷新已有梗的热度：uv run python -m memepulse refresh", file=sys.stderr)


def _discover(
    connection: sqlite3.Connection, counts: dict[str, int] | None, method: str, bvids: list[str] | None,
) -> int:
    """增量同步或定向重分析，只更新发现缓存，不改变已发布的榜单。"""
    try:
        if bvids:
            selection = uploads.reanalyze(connection, bvids, method)
        else:
            selection = uploads.sync(connection, counts or uploads.limits(None), method)
    except (source.SourceError, llm.ModelError) as exc:
        print(f"发现失败: {exc}", file=sys.stderr)
        _show_saved(connection)
        return 1
    _print_selection(selection)
    return 0


def collect(
    connection: sqlite3.Connection,
    fetch: Callable[[], list[Post]] | None = None,
    observed_at: datetime | None = None,
    *,
    page_path: Path = _PAGE_PATH,
    method: str = "rules",
    counts: dict[str, int] | None = None,
    refresh_only: bool = False,
) -> int:
    """执行一次采集，成功则记录批次并渲染页面，失败则保留旧榜。

    Args:
        connection: 已初始化的 SQLite 连接。
        fetch: 指定时走旧热门流程，缺省从 UP 主投稿发现梗。
        counts: 各 UP 主读取的最新投稿数。
        refresh_only: 仅用本地发现记录核实热度。
        observed_at: 观测时间；缺省在抓取成功后取当前 UTC 时间。
        page_path: 榜单 HTML 输出路径。
        method: 筛选方式，取值为 api 或 rules；内部调用不重复预检模型配置。

    Returns:
        进程退出码：成功为 0；来源失败、模型失败或重放既有失败记录为 1。

    Raises:
        ValueError: 筛选方式不受支持。
    """
    if method not in _VALID_METHODS:
        raise ValueError(f"不支持的筛选方式: {method}")

    # 显式观测时间可在抓取前提前识别已有记录，避免重复传输和模型调用。
    if observed_at is not None:
        existing = storage.run_succeeded(connection, observed_at)
        if existing is not None:
            return _finish_existing_run(connection, existing, page_path)

    channel = "uploaders" if fetch is None else "popular"
    selection: uploads.Selection | None = None
    plans = None
    try:
        if fetch is None:
            if refresh_only:
                selection = uploads.load(connection)
                if not selection.count:
                    raise source.SourceError("尚无已分析的投稿，请先运行 discover")
            else:
                selection = uploads.sync(connection, counts or uploads.limits(None), method)
            _print_selection(selection)
            raw_count = selection.count
            if method == "api":
                saved = sum(bool(item.profiles) for item in selection.items)
                print(f"复用梗背景 {saved} 条，需生成检索词 {len(selection.items) - saved} 条", flush=True)
                plans = search_terms.generate(selection.items)
            posts = heat.search(selection.items, observed_at or _utc_now(), plans)
        else:
            posts = fetch()
            raw_count = len(posts)
    except (source.SourceError, llm.ModelError) as exc:
        failed_at = _utc_now() if observed_at is None else observed_at
        error_summary = str(exc).strip() or exc.__class__.__name__
        board = _record_failure(
            connection,
            failed_at,
            error_summary,
            stage="llm" if isinstance(exc, llm.ModelError) else "source",
            channel=channel,
            raw_count=0,
            page_path=page_path,
            method=method,
        )
        print(f"采集失败: {error_summary}", file=sys.stderr)
        if fetch is None and selection is None and not refresh_only:
            _show_saved(connection)
        _print_failure_retention(board, page_path)
        return 1

    # 非失败路径默认在抓取完成后取观测时间，避免把网络耗时算进快照时刻。
    actual_observed_at = _utc_now() if observed_at is None else observed_at
    existing = storage.run_succeeded(connection, actual_observed_at)
    if existing is not None:
        return _finish_existing_run(connection, existing, page_path)

    try:
        if selection is not None:
            candidates = heat.verify(selection.items, posts, method, plans)
            # 只保存审核通过的复用视频，讲解位置单独写入 mentions。
            posts = [post for candidate in candidates for post in candidate.posts]
        elif method == "api":
            candidates = judge.judge_posts(
                posts,
                known=storage.known_memes(connection),
            )
        else:
            candidates = rules.rank_posts(posts)
    except llm.ModelError as exc:
        error_summary = str(exc).strip() or exc.__class__.__name__
        board = _record_failure(
            connection,
            actual_observed_at,
            error_summary,
            stage="llm",
            channel=channel,
            raw_count=raw_count,
            page_path=page_path,
            method=method,
        )
        print(f"模型判断失败: {error_summary}", file=sys.stderr)
        _print_failure_retention(board, page_path)
        return 1

    storage.save_success(
        connection,
        actual_observed_at,
        posts,
        candidates,
        method=method,
        source=channel,
        raw_count=raw_count,
        source_note=selection.note if selection else "",
    )
    board = _render_board(connection, page_path)
    _print_board_summary(board, page_path)
    return 0


def render(connection: sqlite3.Connection, *, page_path: Path = _PAGE_PATH) -> int:
    """离线读取数据库并重新生成榜单页，不访问来源。

    Args:
        connection: 已初始化的 SQLite 连接。
        page_path: 榜单 HTML 输出路径。

    Returns:
        进程退出码，固定为 0。
    """
    board = storage.load_board(connection)
    _render_file(board, page_path)
    print(f"已重新渲染页面: {page_path}")
    return 0


def _positive_limit(value: str) -> int:
    """校验投稿上限，避免意外触发全量转写。"""
    limit = int(value)
    if limit <= 0:
        raise argparse.ArgumentTypeError("每位 UP 主的投稿上限必须为正整数")
    return limit


def _build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。

    Returns:
        参数解析器实例。
    """
    parser = argparse.ArgumentParser(prog="python -m memepulse", description="MemePulse 中文热梗榜")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("check-cookie", help="只检查 B 站登录状态，不读写投稿冷却记录")
    collect_parser = subparsers.add_parser("collect", help="采集一次并生成榜单页")
    collect_parser.add_argument(
        "--source", choices=("uploaders", "popular"), default="uploaders",
        help="默认从两位 UP 主的投稿发现梗，popular 显式使用旧综合热门流程",
    )
    discover_parser = subparsers.add_parser("discover", help="仅增量发现梗，保存到本地")
    refresh_parser = subparsers.add_parser("refresh", help="仅用已保存的梗重新搜索并刷新热度")
    scope = discover_parser.add_mutually_exclusive_group()
    scope.add_argument("--reanalyze", nargs="+", metavar="BV", help="仅重分析指定投稿的本地逐字稿")
    for command in (collect_parser, scope):
        command.add_argument(
            "--limit", type=_positive_limit,
            help="统一覆盖每位 UP 主的投稿数，默认读取 MEMEPULSE_UP_LIMIT_<UID>，未配置时取 2",
        )
    for command in (collect_parser, discover_parser, refresh_parser):
        command.add_argument(
            "--judge", choices=("api", "rules"),
            help="api 调用模型接口，rules 使用本地规则；默认按 .env 与模型环境变量自动选择",
        )
    subparsers.add_parser("render", help="离线重新生成榜单页")
    return parser


def _resolve_method(requested: str | None) -> str:
    """确定本次采集使用的筛选方式。

    Args:
        requested: 命令行显式传入的筛选方式；未传入时为 None。

    Returns:
        api 或 rules。未显式指定时由 llm.has_config 判断是否配置模型。

    Raises:
        llm.ModelError: 读取模型配置失败时抛出。
    """
    if requested is not None:
        return requested
    return "api" if llm.has_config() else "rules"


def _report_model_config_error(exc: llm.ModelError) -> None:
    """输出模型配置失败原因及 .env、环境变量配置指引。

    Args:
        exc: 读取或校验模型配置时的异常。
    """
    summary = str(exc).strip() or exc.__class__.__name__
    print(f"模型配置错误: {summary}", file=sys.stderr)
    print(
        "请在运行目录的 .env 中配置 MEMEPULSE_BASE_URL、MEMEPULSE_MODEL、MEMEPULSE_API_KEY，"
        "或设置同名环境变量后重试；也可使用 --judge rules 改用本地规则筛选。",
        file=sys.stderr,
    )


def _validate_model_config() -> bool:
    """在打开数据库与抓取来源前预检模型配置。

    Returns:
        配置有效时为 True；缺少或非法配置并已输出指南时为 False。
    """
    try:
        llm.validate_config()
    except llm.ModelError as exc:
        _report_model_config_error(exc)
        return False
    return True


def _open_database() -> sqlite3.Connection:
    """打开本地 SQLite 数据库并初始化表结构。

    Returns:
        已初始化的数据库连接。
    """
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(_DB_PATH)
    storage.initialize(connection)
    return connection


def main(argv: list[str] | None = None) -> int:
    """命令行主函数。

    Args:
        argv: 命令行参数列表；缺省读取进程参数。

    Returns:
        进程退出码。
    """
    args = _build_parser().parse_args(argv)
    if args.command == "check-cookie":
        return auth.check_cookie()
    if args.command == "render":
        connection = _open_database()
        try:
            return render(connection, page_path=_PAGE_PATH)
        finally:
            connection.close()

    counts = None
    if (args.command == "discover" and not args.reanalyze) or (
        args.command == "collect" and args.source == "uploaders"
    ):
        try:
            counts = uploads.limits(args.limit)
        except (ValueError, OSError) as exc:
            print(f"投稿数量配置错误: {exc}", file=sys.stderr)
            return 2

    try:
        method = _resolve_method(args.judge)
    except llm.ModelError as exc:
        _report_model_config_error(exc)
        return 2
    if method == "api" and not _validate_model_config():
        return 2

    connection = _open_database()
    try:
        if args.command == "discover":
            return _discover(connection, counts, method, args.reanalyze)
        return collect(
            connection,
            source.fetch_posts if args.command == "collect" and args.source == "popular" else None,
            counts=counts,
            refresh_only=args.command == "refresh",
            page_path=_PAGE_PATH,
            method=method,
        )
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
