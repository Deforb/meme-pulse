"""按 UID 增量同步投稿，独立保存逐视频发现结果。"""

from __future__ import annotations

import asyncio
import math
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from bili_understanding import (
    AnalysisOptions, AnalysisService, BilibiliClient, JobRecord, Repository, Settings,
)
from bili_understanding.bilibili import HttpFetcher
# 固定在 uv.lock 的视频库版本。沿用批量入口的限速、风控识别和共享冷却。
from bili_understanding.uploader import _BatchFetcher, _BatchStopped
from dotenv import dotenv_values
from pydantic import TypeAdapter

from . import llm, storage
from .discovery import LANGUAGE, UPLOADERS, Clip, Discovery, discover, read_manifest
from .models import Meme
from .source import SourceError

_RESULTS = TypeAdapter(list[Discovery])


@dataclass(frozen=True)
class Selection:
    """各 UP 主最近一次成功读取的列表中，已经分析完成的投稿。"""

    items: list[Discovery]
    count: int
    note: str
    empty_bvids: tuple[str, ...] = ()


def limits(override: int | None) -> dict[str, int]:
    """按命令行、进程环境、当前目录 .env 的优先级确定每人投稿数。"""
    if override is not None:
        return dict.fromkeys(UPLOADERS, override)
    values = dotenv_values(Path(".env"), encoding="utf-8-sig", interpolate=False)
    result: dict[str, int] = {}
    for uid in UPLOADERS:
        key = f"MEMEPULSE_UP_LIMIT_{uid}"
        value = (os.environ.get(key, values.get(key)) or "").strip() or "2"
        if not value.isascii() or not value.isdecimal() or int(value) < 1:
            raise ValueError(f"{key} 必须为正整数")
        result[uid] = int(value)
    return result


def _select(connection: sqlite3.Connection, uid: str, bvids: list[str]) -> None:
    """更新最新投稿的顺序，调小上限也保留范围外的历史缓存。"""
    if not bvids:
        raise SourceError(f"UP 主 {uid} 没有可读取的投稿")
    with connection:
        connection.execute("UPDATE upload_cache SET position = NULL WHERE uid = ?", (uid,))
        connection.executemany(
            """INSERT INTO upload_cache(uid, bvid, position) VALUES (?, ?, ?)
               ON CONFLICT(uid, bvid) DO UPDATE SET position = excluded.position""",
            [(uid, bvid, i) for i, bvid in enumerate(bvids)],
        )


def _save(
    connection: sqlite3.Connection, uid: str, bvid: str, clips: list[Clip], known: tuple[Meme, ...],
    method: str,
) -> None:
    """全部分 P 通过后将发现结果和语言一起保存，空数组也表示已处理。

    Args:
        connection: 梗脉数据库连接。
        uid: 投稿所属的 UP 主。
        bvid: 当前投稿编号。
        clips: 已验证的全部中文逐字稿。
        known: 供梗名对齐的历史记录。
        method: 本次发现方式。
    """
    if not clips or any(c.video.bvid != bvid for c in clips):
        raise SourceError(f"{bvid} 缺少完整的分 P 数据")
    data = _RESULTS.dump_json(discover(clips, known, method)).decode("utf-8")
    with connection:
        connection.execute(
            "UPDATE upload_cache SET discoveries = ?, language = ? WHERE uid = ? AND bvid = ?",
            (data, LANGUAGE, uid, bvid),
        )


def _import_exports(connection: sqlite3.Connection, method: str) -> None:
    """首次使用时导入每位 UP 主最近的有效中文清单。

    Args:
        connection: 梗脉数据库连接。
        method: 导入逐字稿时的发现方式。
    """
    for uid in UPLOADERS:
        if connection.execute("SELECT 1 FROM upload_cache WHERE uid = ?", (uid,)).fetchone():
            continue
        directory = Path("data/uploads") / uid
        # 指定语言的新版导出位于语言子目录，旧版清单需逐条检查逐字稿。
        paths = [p for root in (directory, directory / LANGUAGE) for p in root.glob("manifest-*.jsonl")]
        manifests = sorted(paths, key=lambda p: p.stat().st_mtime_ns)
        for path in reversed(manifests):
            try:
                clips = read_manifest(path)
            except (ValueError, OSError, SourceError):
                continue
            groups: dict[str, list[Clip]] = {}
            for clip in clips:
                groups.setdefault(clip.video.bvid, []).append(clip)
            _select(connection, uid, list(groups))
            known = storage.known_memes(connection)
            for bvid, parts in groups.items():
                _save(connection, uid, bvid, parts, known, method)
            print(f"UP 主 {uid}：导入已有逐字稿 {len(groups)} 条")
            break


def load(connection: sqlite3.Connection, *, import_exports: bool = True) -> Selection:
    """只从本地读最近选中的投稿，合并不同视频的同一梗和出处。

    Args:
        connection: 已初始化的梗脉数据库连接。
        import_exports: 首次读取时是否允许从旧版导出恢复本地规则结果。

    Returns:
        合并后的发现记录和分析进度，空结果列表不含尚未完成的投稿。
    """
    if import_exports:
        _import_exports(connection, "rules")
    merged: dict[str, Discovery] = {}
    empty_bvids: list[str] = []
    count = 0
    coverage: list[str] = []
    for uid in UPLOADERS:
        rows = connection.execute(
            """SELECT bvid, CASE WHEN language = ? THEN discoveries END FROM upload_cache
               WHERE uid = ? AND position IS NOT NULL ORDER BY position""",
            (LANGUAGE, uid),
        ).fetchall()
        completed = 0
        for bvid, data in rows:
            if data is None:
                continue
            completed += 1
            try:
                items = _RESULTS.validate_json(data)
            except ValueError as exc:
                raise SourceError(f"UP 主 {uid} 的本地发现记录无效") from exc
            if not items:
                empty_bvids.append(bvid)
            for item in items:
                prior = merged.get(item.meme.key)
                if prior:
                    aliases = tuple(dict.fromkeys(prior.aliases + item.aliases))
                    item = replace(prior, aliases=aliases, mentions=prior.mentions + item.mentions,
                                   profiles=prior.profiles + item.profiles)
                merged[item.meme.key] = item
        count += completed
        label = f"{completed}/{len(rows)} 条" if rows else "暂无数据"
        coverage.append(f"{uid} {label}")
    return Selection(list(merged.values()), count, "投稿 · " + "，".join(coverage), tuple(empty_bvids))


def _cached_clips(db: sqlite3.Connection, bvid: str) -> list[Clip]:
    """从视频库任务记录读取每个分 P 最近一次完成的标题和逐字稿。"""
    rows = db.execute(
        """SELECT part, payload FROM jobs WHERE input = ? AND status = 'completed'
           ORDER BY part, updated_at DESC""", (bvid,),
    )
    clips: dict[int, Clip] = {}
    for part, payload in rows:
        if part in clips:
            continue
        job = JobRecord.model_validate_json(payload)
        if (not job.video or not job.transcript or job.video.bvid != bvid
                or job.video.part_number != part):
            raise SourceError(f"{bvid} 本地分 P 记录不完整")
        clips[part] = Clip(job.video, job.transcript)
    if not clips or list(clips) != list(range(1, len(clips) + 1)):
        raise SourceError(f"{bvid} 缺少本地逐字稿或分 P 不连续")
    return list(clips.values())


def reanalyze(connection: sqlite3.Connection, bvids: list[str], method: str) -> Selection:
    """仅重算指定的已完成投稿，保留列表范围、顺序和其他缓存。

    Args:
        connection: 梗脉数据库连接。
        bvids: 需要重算的投稿编号。
        method: 本次发现方式。

    Returns:
        更新后当前选中范围的全部发现记录。
    """
    known = storage.known_memes(connection)
    targets = dict.fromkeys(bvids)
    try:
        uri = Path(Settings().resolved_database_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            for i, bvid in enumerate(targets, 1):
                row = connection.execute(
                    """SELECT uid FROM upload_cache WHERE bvid = ? AND language = ?
                       AND discoveries IS NOT NULL AND position IS NOT NULL""", (bvid, LANGUAGE),
                ).fetchone()
                if not row:
                    raise SourceError(f"当前列表中没有已分析的投稿 {bvid}")
                print(f"重分析本地逐字稿 [{i}/{len(targets)}] {bvid}", flush=True)
                clips = _cached_clips(db, bvid)
                _save(connection, row[0], bvid, clips, known, method)
    except (ValueError, sqlite3.Error, OSError):
        raise SourceError("本地逐字稿任务无法读取，请检查视频库缓存") from None
    return load(connection, import_exports=False)


async def _check_cooldown(repository: Repository, reason: str = "") -> None:
    """按库中实际截止时间显示本机恢复时间，重跑不会延长冷却。"""
    until = await repository.get_uploader_cooldown_until()
    remaining = math.ceil(until - time.time())
    if remaining <= 0:
        return
    local = datetime.fromtimestamp(math.ceil(until)).astimezone()
    prefix = f"{reason}。" if reason else ""
    raise SourceError(
        f"{prefix}投稿采集冷却中，预计 {local:%Y-%m-%d %H:%M:%S} 恢复"
        f"（本机时间，剩余 {remaining} 秒）"
    )


async def _analyze(client: BilibiliClient, service: AnalysisService, bvid: str) -> list[Clip]:
    """为投稿的每个分 P 获取中文字幕或本地中文转写。

    Args:
        client: 用于解析投稿的 B 站客户端。
        service: 视频分析服务。
        bvid: 投稿编号。

    Returns:
        所有已验证的中文分 P。
    """
    clips: list[Clip] = []
    for part in await client.resolve_parts(bvid):
        job = await service.repository.create_job(JobRecord(input=bvid, part=part.info.part_number))
        job = await service.run(
            job.id, AnalysisOptions(
                language=LANGUAGE, enable_asr=True, enable_bcut_asr=False, enable_summary=False,
            ),
            resolution=part,
        )
        if not job.transcript:
            raise SourceError(f"{bvid} 没有可用的中文逐字稿")
        clips.append(Clip(part.info, job.transcript))
    return clips


async def _sync(connection: sqlite3.Connection, counts: dict[str, int], method: str) -> None:
    """串行读取投稿列表，只为缺少中文发现结果的 BV 请求详情和字幕。

    Args:
        connection: 梗脉数据库连接。
        counts: 各 UP 主的投稿数量上限。
        method: 本次发现方式。
    """
    settings = Settings()
    if settings.ytdlp_cookies_file and not settings.ytdlp_cookies_file.is_file():
        print("BILIBILI_COOKIES_FILE 指向的文件不存在，yt-dlp 将不使用该文件")
        settings = settings.model_copy(update={"ytdlp_cookies_file": None})
    print("B 站登录 Cookie：" + ("已配置" if settings.bilibili_cookie else "未配置"), flush=True)
    repository = Repository(settings.resolved_database_path)
    transport = HttpFetcher(settings.request_timeout)
    client = BilibiliClient(
        cookie=settings.bilibili_cookie, fetcher=_BatchFetcher(transport, repository, 2.0),
    )
    service = AnalysisService(settings, repository, client=client)
    known = storage.known_memes(connection)
    try:
        await repository.initialize()
        await _check_cooldown(repository)
        for uid, limit in counts.items():
            print(f"正在读取 UP 主 {uid} 最新 {limit} 条投稿…", flush=True)
            bvids = [bv async for bv in client.iter_submissions(uid, limit=limit)]
            _select(connection, uid, bvids)
            pending = connection.execute(
                """SELECT bvid FROM upload_cache WHERE uid = ? AND position IS NOT NULL
                   AND (discoveries IS NULL OR language IS NOT ?) ORDER BY position""",
                (uid, LANGUAGE),
            ).fetchall()
            print(f"UP 主 {uid}：复用 {len(bvids) - len(pending)} 条，待分析 {len(pending)} 条")
            for i, (bvid,) in enumerate(pending, 1):
                print(f"提取中文字幕或本地中文转写 [{i}/{len(pending)}] {bvid}", flush=True)
                clips = await _analyze(client, service, bvid)
                _save(connection, uid, bvid, clips, known, method)
    except _BatchStopped as exc:
        reason = f"UP 主 {uid}：{exc}"
        await _check_cooldown(repository, reason)
        raise SourceError(reason) from exc
    finally:
        await transport.aclose()
        await repository.close()


def sync(connection: sqlite3.Connection, counts: dict[str, int], method: str = "rules") -> Selection:
    """按指定方式增量发现，保留模型异常，隐藏视频库错误中的登录信息。"""
    try:
        _import_exports(connection, method)
        asyncio.run(_sync(connection, counts, method))
        return load(connection, import_exports=False)
    except (SourceError, llm.ModelError):
        raise
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        raise SourceError("投稿提取失败，请检查 B 站登录状态、网络和本地转写配置") from exc
