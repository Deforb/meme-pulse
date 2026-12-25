"""增量发现、按 UID 配置、投稿冷却和独立热度刷新测试。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import unittest
from collections.abc import AsyncIterator
from contextlib import chdir, closing, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
from bili_understanding import TranscriptPipeline, VideoResolution

from memepulse import __main__ as cli
from memepulse import heat, llm, storage, uploads
from memepulse.models import Post
from memepulse.source import SourceError
from tests.test_discovery import PROFILE, make_clip

A, B = uploads.UPLOADERS
BV1, BV2, BV3 = "BV1JVUDzjE7t", "BV1K5UfzUEmA", "BV1LvUszKEa7"


class UploadTests(unittest.TestCase):
    """在隔离目录中模拟视频服务，实际读写两套 SQLite 缓存。"""

    def setUp(self) -> None:
        """隔离 .env、文件和进程环境，禁止对外发请求。"""
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(root))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.network = self.enterContext(patch.object(uploads, "HttpFetcher", return_value=AsyncMock()))
        self.network.return_value.side_effect = AssertionError("不应联网")
        self.enterContext(patch.object(heat, "search", side_effect=AssertionError("不应搜索")))
        self.enterContext(patch.object(llm, "generate", side_effect=AssertionError("不应调用模型")))
        self.lists = {A: [BV1, BV2], B: [BV3]}
        self.calls: list[tuple[str, int]] = []

    async def submissions(self, uid: str, limit: int) -> AsyncIterator[str]:
        """模拟按发布时间排序的投稿列表。"""
        self.calls.append((uid, limit))
        for bvid in self.lists[uid][:limit]:
            yield bvid

    def test_reanalyze_only_requested_completed_jobs(self) -> None:
        """只读本地任务重算指定 BV，失败保留前次结果，不影响其他投稿和榜单。"""
        args = ["discover", "--judge", "api", "--reanalyze", BV1, BV1]
        self.assertEqual(cli.main(args), 2)
        self.assertFalse(Path("data").exists())
        clip = make_clip("愤怒的狗？", "恨怒的狗")
        clip.video.part_number = 1
        job = uploads.JobRecord(input=BV1, part=1, video=clip.video, transcript=clip.transcript)
        with closing(cli._open_database()) as db, closing(sqlite3.connect(uploads.Settings().resolved_database_path)) as jobs:
            uploads._select(db, A, [BV1, BV2])
            db.execute("UPDATE upload_cache SET discoveries='[]', language='zh'")
            db.commit()
            jobs.execute("CREATE TABLE jobs(input, part, status, payload, updated_at)")
            jobs.execute("INSERT INTO jobs VALUES (?,1,'completed',?,1)", (BV1, job.model_dump_json()))
            jobs.commit()
            reply = json.dumps({"memes": [{"name": "愤怒的狗", "segment": 2, "profile": PROFILE}]})
            with patch.object(llm, "validate_config"), patch.object(llm, "generate", return_value=reply) as model:
                self.assertEqual(cli.main(args), 0)
                model.assert_called_once()
                saved = uploads.load(db)
                self.assertEqual(saved.empty_bvids, (BV2,))
                self.assertEqual(saved.items[0].meme.name, "愤怒的狗")
                self.assertEqual(saved.items[0].profiles[0].model_dump(), PROFILE)
                model.return_value = "{}"
                self.assertEqual(cli.main(args), 1)
                self.assertEqual(uploads.load(db), saved)
                self.assertEqual(cli.main([*args[:-2], BV2]), 1)
            self.network.assert_not_called()
            self.assertFalse(Path("index.html").exists())

    def test_merge_profiles_without_losing_legacy_mentions(self) -> None:
        """同梗保留不同讲解来源，混入旧版记录仍可读回背景与全部出处。"""
        with closing(cli._open_database()) as db:
            uploads._select(db, A, [BV1, BV2, BV3])
            for bvid in (BV1, BV2):
                profile = {**PROFILE, "keywords": ["第一种写法" if bvid == BV1 else "第二种写法"]}
                reply = json.dumps({"memes": [{"name": "毁灭大专", "segment": 2, "profile": profile}]})
                with patch.object(llm, "generate", return_value=reply):
                    uploads._save(db, A, bvid, [make_clip(bvid=bvid)], (), "api")
            uploads._save(db, A, BV3, [make_clip(bvid=BV3)], (), "rules")
            db.execute("UPDATE upload_cache SET discoveries=json_remove(discoveries, '$[0].profiles') WHERE bvid=?", (BV3,))
            item, = uploads.load(db).items
            self.assertEqual([a.bvid for a in item.mentions], [BV1, BV2, BV3])
            self.assertEqual([p.keywords[0] for p in item.profiles], ["第一种写法", "第二种写法"])

    def test_collect_api_discovery_failure(self) -> None:
        """投稿发现的模型错误按 llm 记录，不能进入热度搜索或写入空结果。"""
        with (
            closing(cli._open_database()) as db,
            patch.object(uploads.BilibiliClient, "iter_submissions", self.submissions),
            patch.object(uploads, "_analyze", return_value=[make_clip()]),
            patch.object(llm, "generate", return_value="{}"),
        ):
            self.assertEqual(cli.collect(db, counts={A: 1}, method="api"), 1)
            self.assertEqual(db.execute("SELECT failure_stage FROM runs").fetchone(), ("llm",))
            self.assertEqual(uploads.load(db).count, 0)

    def test_config_priority_and_invalid_preflight(self) -> None:
        """命令行统一覆盖环境变量和文件，非法值在打开 SQLite 前退出。"""
        Path(".env").write_text(
            f"MEMEPULSE_UP_LIMIT_{A}=4\nMEMEPULSE_UP_LIMIT_{B}=5\n", encoding="utf-8-sig"
        )
        self.assertEqual(uploads.limits(None), {A: 4, B: 5})
        os.environ[f"MEMEPULSE_UP_LIMIT_{A}"] = "3"
        self.assertEqual(uploads.limits(None), {A: 3, B: 5})
        os.environ[f"MEMEPULSE_UP_LIMIT_{B}"] = "0"
        self.assertEqual(uploads.limits(6), {A: 6, B: 6})
        self.assertEqual(cli.main(["discover"]), 2)
        self.assertEqual(cli.main(["collect"]), 2)
        self.assertIn(f"MEMEPULSE_UP_LIMIT_{B}", self.err.getvalue())
        self.assertFalse(Path("data").exists())

    def test_incremental_discovery_and_refresh(self) -> None:
        """识别过或无梗的视频不再提取，缩小再扩大上限也不重复请求。"""
        Path(".env").write_text(
            f"MEMEPULSE_UP_LIMIT_{A}=2\nMEMEPULSE_UP_LIMIT_{B}=1\nBILIBILI_COOKIE=test=1\n",
            encoding="utf-8",
        )
        clips = [
            make_clip(), make_clip("日常", "普通内容", BV2),
            make_clip("毁灭大专是什么梗", "毁灭大专", BV3),
        ]
        with (
            patch.object(uploads.BilibiliClient, "iter_submissions", self.submissions),
            patch.object(uploads, "_analyze", side_effect=[[c] for c in clips]) as analyze,
        ):
            self.assertEqual(cli.main(["discover"]), 0)
            self.assertEqual(self.calls, [(A, 2), (B, 1)])
            self.assertEqual(analyze.await_args.args[0].cookie, "test=1")
            self.assertEqual(cli.main(["discover", "--limit", "1"]), 0)
            self.assertEqual(cli.main(["discover"]), 0)
            self.assertEqual(analyze.await_count, 3)
        self.assertIn(f"未发现梗的投稿：{BV2}", self.out.getvalue())
        self.assertFalse(Path("index.html").exists())
        with closing(cli._open_database()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)
            saved = uploads.load(db)
            self.assertEqual(saved.count, 3)
            self.assertEqual(saved.empty_bvids, (BV2,))
            self.assertEqual(len(saved.items), 1)
            self.assertEqual(len(saved.items[0].mentions), 2)

        post = Post("BV1234567890", "毁灭大专", 90123, 50123, author_id="20")
        with (
            patch.object(uploads, "sync", side_effect=AssertionError("禁止发现投稿")),
            patch.object(heat, "search", return_value=[post]) as search,
        ):
            self.assertEqual(cli.main(["refresh", "--judge", "rules"]), 0)
            self.assertEqual(search.call_args.args[0], saved.items)
        with closing(cli._open_database()) as db:
            board = storage.load_board(db)
            self.assertEqual(board.raw_count, 3)
            self.assertEqual(board.source_note, saved.note)
            self.assertEqual(board.candidates[0].posts, (post,))
            self.assertEqual(board.candidates[0].mentions, saved.items[0].mentions)

    def test_failed_video_retries_only_missing_and_keeps_first(self) -> None:
        """第二条失败仍可独立刷新第一条，之后只补未完成视频。"""
        with (
            patch.object(uploads.BilibiliClient, "iter_submissions", self.submissions),
            patch.object(uploads, "_analyze", side_effect=[
                [make_clip()], SourceError("分 P 失败"), [make_clip(bvid=BV2)], [make_clip(bvid=BV3)],
            ]) as analyze,
        ):
            self.assertEqual(cli.main(["discover"]), 1)
            with closing(cli._open_database()) as db:
                first = uploads.load(db)
                self.assertEqual(first.count, 1)
                self.assertEqual(first.empty_bvids, ())
                self.assertIn("1/2", first.note)
                self.assertIn("暂无数据", first.note)
            with patch.object(heat, "search", return_value=[]):
                self.assertEqual(cli.main(["refresh"]), 0)
            self.assertIn("暂无数据", Path("index.html").read_text(encoding="utf-8"))
            self.assertEqual(cli.main(["discover"]), 0)
            self.assertEqual([c.args[-1] for c in analyze.await_args_list], [BV1, BV2, BV2, BV3])

    def test_cooldown_deadline_and_no_repeat_request(self) -> None:
        """让真实库处理模拟 412，冷却后再次运行不会联网或重置倒计时。"""
        transport = self.network.return_value
        transport.side_effect = None
        transport.return_value = httpx.Response(412)
        with patch("time.time", return_value=1_798_100_000):
            self.assertEqual(cli.main(["discover"]), 1)
        with patch("time.time", return_value=1_798_100_493):
            self.assertEqual(cli.main(["discover"]), 1)
        self.assertEqual(transport.await_count, 1)
        self.assertIn("剩余 407 秒", self.err.getvalue())
        local = datetime.fromtimestamp(1_798_100_900).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(self.err.getvalue().count(local), 2)

    def test_service_processes_every_part_without_cloud_asr(self) -> None:
        """真实调用视频库的任务入口参数，检查多分 P 和云端开关。"""
        clip = make_clip()
        parts = [
            VideoResolution(clip.video.model_copy(update={"part_number": i}), i, "")
            for i in (1, 2)
        ]
        self.lists = {A: [BV1]}
        with (
            closing(cli._open_database()) as db,
            patch.object(uploads.BilibiliClient, "iter_submissions", self.submissions),
            patch.object(uploads.BilibiliClient, "resolve_parts", return_value=parts) as resolve,
            patch.object(uploads.AnalysisService, "run", return_value=clip) as run,
        ):
            uploads.sync(db, {A: 1})
            selected = uploads.sync(db, {A: 1})
            resolve.assert_awaited_once_with(BV1)
            self.assertEqual(run.await_count, 2)
            for call in run.await_args_list:
                options = call.args[1]
                self.assertEqual(options.language, "zh")
                self.assertTrue(options.enable_asr)
                self.assertFalse(options.enable_bcut_asr)
                self.assertFalse(options.enable_summary)
            self.assertEqual([m.part for m in selected.items[0].mentions], [1, 2])

    def test_english_cache_and_player_tracks_fall_through_to_chinese_asr(self) -> None:
        """真实调用视频库，验证旧缓存和播放器都只有英文时直接使用中文转写。"""
        clip = make_clip("吴一把是什么梗", "吴一把")
        part = VideoResolution(clip.video, "1", "https://example.test/video")
        old = make_clip(speech="Wu Yi Ba", source="bilibili_subtitle").transcript
        old.language = "ai-en"
        repository = uploads.Repository(uploads.Settings().resolved_database_path)
        asyncio.run(repository.initialize())
        asyncio.run(repository.save_transcript_cache(BV1, clip.video.part_number, old))
        tracks = [{"lan": "ai-en", "subtitle_url": "//example.test/en.json"}]
        player = {"code": 0, "data": {"subtitle": {"subtitles": tracks}}}
        with (
            closing(cli._open_database()) as db,
            patch.object(uploads.BilibiliClient, "iter_submissions", self.submissions),
            patch.object(uploads.BilibiliClient, "resolve_parts", return_value=[part]),
            patch.object(uploads.BilibiliClient, "_fetch_player_payload", return_value=player),
            patch.object(uploads.BilibiliClient, "_download_subtitle_track") as download,
            patch.object(TranscriptPipeline, "_fetch_yt_dlp_subtitle", side_effect=ValueError) as yt,
            patch.object(TranscriptPipeline, "_fetch_asr_transcript", return_value=clip.transcript) as asr,
        ):
            result = uploads.sync(db, {A: 1})
            download.assert_not_awaited()
            yt.assert_awaited_once_with(part.source_url, "zh")
            self.assertEqual(asr.await_args.kwargs["language"], "zh")
            self.assertEqual(result.items[0].meme.name, "吴一把")

    def test_old_results_without_language_require_chinese_reanalysis(self) -> None:
        """旧版发现缓存不能通过刷新进入榜单，重新分析后可增量复用。"""
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("""CREATE TABLE upload_cache (
                uid TEXT, bvid TEXT, position INTEGER, discoveries TEXT, PRIMARY KEY(uid, bvid)
            )""")
            db.execute("INSERT INTO upload_cache VALUES (?, ?, 0, '[]')", (A, BV1))
            storage.initialize(db)
            self.assertEqual(uploads.load(db).count, 0)
            with (
                patch.object(uploads.BilibiliClient, "iter_submissions", self.submissions),
                patch.object(uploads, "_analyze", return_value=[make_clip()]) as analyze,
            ):
                selected = uploads.sync(db, {A: 1})
                storage.initialize(db)
                self.assertEqual(uploads.sync(db, {A: 1}), selected)
                analyze.assert_awaited_once()
            self.assertEqual(selected.items[0].meme.name, "毁灭大专")
            db.execute("UPDATE upload_cache SET language = 'ai-en'")
            self.assertEqual(uploads.load(db).count, 0)

    def test_refresh_recovers_old_exports_during_cooldown(self) -> None:
        """已有有效清单可用于第一次独立刷新，后续空清单不应冲掉缓存。"""
        clip = make_clip()
        directory = Path("data/uploads") / A
        directory.mkdir(parents=True)
        (directory / "manifest-a.jsonl").write_text(json.dumps({
            "bvid": BV1, "video": clip.video.model_dump(), "status": "cached",
        }), encoding="utf-8")
        (directory / "manifest-b.jsonl").touch()
        (directory / f"{BV1}-P2.json").write_text(clip.transcript.model_dump_json(), encoding="utf-8")
        with patch.object(heat, "search", return_value=[]):
            self.assertEqual(cli.main(["refresh"]), 0)
        self.network.assert_not_called()
        html = Path("index.html").read_text(encoding="utf-8")
        self.assertIn("毁灭大专", html)
        self.assertIn("暂无数据", html)

    def test_import_only_chinese_exports(self) -> None:
        """不导入旧英文清单，允许从新版 zh 目录恢复中文记录。"""
        clip = make_clip("吴一把是什么梗", "吴一把", source="bilibili_subtitle")
        root = Path("data/uploads") / B
        manifest = json.dumps({
            "bvid": BV1, "video": clip.video.model_dump(), "status": "cached",
        })
        with closing(cli._open_database()) as db:
            for folder, language, expected in ((root, "ai-en", 0), (root / "zh", "ai-zh", 1)):
                folder.mkdir(parents=True)
                (folder / "manifest-a.jsonl").write_text(manifest, encoding="utf-8")
                transcript = clip.transcript.model_copy(update={"language": language})
                (folder / f"{BV1}-P2.json").write_text(transcript.model_dump_json(), encoding="utf-8")
                self.assertEqual(uploads.load(db).count, expected)
            self.assertEqual(uploads.load(db).items[0].meme.name, "吴一把")
        self.network.assert_not_called()

    def test_empty_refresh_retains_board(self) -> None:
        """无发现记录时不搜索、不产生虚假成功批次。"""
        self.assertEqual(cli.main(["refresh"]), 1)
        self.assertIn("请先运行 discover", self.err.getvalue())
        with closing(cli._open_database()) as db:
            self.assertIsNone(storage.load_board(db).observed_at)

    def test_no_partial_video_is_cached_when_later_part_fails(self) -> None:
        """分 P 中途失败不把前几个分 P 当成完整视频，保留重试机会。"""
        clip = make_clip()
        parts = [
            VideoResolution(clip.video.model_copy(update={"part_number": i}), i, "")
            for i in (1, 2)
        ]
        self.lists = {A: [BV1]}
        with (
            closing(cli._open_database()) as db,
            patch.object(uploads.BilibiliClient, "iter_submissions", self.submissions),
            patch.object(uploads.BilibiliClient, "resolve_parts", return_value=parts),
            patch.object(uploads.AnalysisService, "run", side_effect=[clip, RuntimeError("失败")]),
        ):
            with self.assertRaises(SourceError):
                uploads.sync(db, {A: 1})
            self.assertEqual(uploads.load(db).count, 0)
            self.assertIsNone(db.execute("SELECT discoveries FROM upload_cache").fetchone()[0])
