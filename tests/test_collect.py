"""采集入口与页面生成的离线固定样例测试。"""

from __future__ import annotations

import io
import os
import sqlite3
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from memepulse import __main__ as cli
from memepulse import discovery, page, source, storage, uploads
from memepulse.models import Board, Candidate, Meme, Post
from tests.test_discovery import make_clip

UTC = timezone.utc


def _file_board(db_path: Path) -> Board:
    """从临时文件数据库读取当前榜单。

    Args:
        db_path: 临时 SQLite 文件路径。

    Returns:
        数据库中的当前榜单。
    """
    connection = sqlite3.connect(db_path)
    try:
        return storage.load_board(connection)
    finally:
        connection.close()


class CollectTest(unittest.TestCase):
    """串起入口、规则、存储与页面的关键集成场景。"""

    def setUp(self) -> None:
        """创建临时数据库与页面路径。"""
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.work_dir = Path(temp_dir.name)
        self.page_path = self.work_dir / "index.html"
        self.db_path = self.work_dir / "memepulse.sqlite3"
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        storage.initialize(self.db)

    def run_collect(
        self,
        fetch: Mock,
        observed_at: datetime | None,
        *,
        method: str = "rules",
    ) -> tuple[int, str, str]:
        """执行入口采集并捕获输出。

        Args:
            fetch: 替换真实来源的抓取函数。
            observed_at: 观测时间；None 表示由入口自取。
            method: 筛选方式，默认 rules。

        Returns:
            退出码、标准输出和标准错误。
        """
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.collect(
                self.db,
                fetch,
                observed_at,
                page_path=self.page_path,
                method=method,
            )
        return code, out.getvalue(), err.getvalue()

    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        """在隔离的临时工作目录、数据库和页面路径下执行主函数并捕获输出。

        Args:
            argv: 命令行参数列表。

        Returns:
            退出码、标准输出和标准错误。
        """
        out, err = io.StringIO(), io.StringIO()
        with (
            chdir(self.work_dir),
            patch.object(cli, "_DB_PATH", self.db_path),
            patch.object(cli, "_PAGE_PATH", self.page_path),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_uploaders_default_persists_mentions_and_evidence_separately(self) -> None:
        """默认渠道只查两位 UP 主，离线恢复出处、用例和无证据的待确认项。"""
        clips = [
            make_clip(),
            make_clip("左右为男是什么梗", "左右为男", "BV1K5UfzUEmA"),
        ]
        post = Post("BV1LvUszKEa7", "左右为男<script>", 80000, 50000, author_id="42")
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(uploads, "sync", return_value=uploads.Selection(
                discovery.discover(clips, ()), 2, "投稿范围",
            )) as fetch,
            patch.object(cli.heat, "search", return_value=[post]),
            patch.object(cli.source, "fetch_posts", side_effect=AssertionError),
        ):
            code, out, err = self.run_main(["collect", "--limit", "3"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("讲解投稿: 2", out)
        self.assertEqual(fetch.call_args.args[1], {"1544008396": 3, "94510621": 3})
        board = _file_board(self.db_path)
        self.assertEqual((board.source, board.raw_count), ("uploaders", 2))
        confirmed, pending = board.candidates
        self.assertTrue(confirmed.confirmed)
        self.assertEqual(confirmed.posts, (post,))
        self.assertEqual(pending.posts, ())
        self.assertEqual(pending.mentions[0].second, 12)
        db = sqlite3.connect(self.db_path)
        self.addCleanup(db.close)
        for table, count in (("mentions", 2), ("heat_snapshots", 1), ("posts", 1)):
            self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], count)
        with (
            patch.object(uploads, "sync", side_effect=AssertionError),
            patch.object(cli.heat, "search", side_effect=AssertionError),
        ):
            self.assertEqual(self.run_main(["render"])[0], 0)
        html = self.page_path.read_text(encoding="utf-8")
        self.assertNotIn("综合热门", html)
        self.assertIn("暂未找到独立用例", html)
        self.assertIn("作者&lt;&amp;&gt;", html)
        self.assertIn("左右为男&lt;script&gt;", html)
        self.assertIn("BV1JVUDzjE7t/?p=2&amp;t=12", html)
        self.assertIn("1 位作者 · 1 条用例", html)

    def test_uploaders_failure_preserves_last_success_and_replay(self) -> None:
        """搜索、审核和关键词生成失败均保留旧榜，重放时不重复请求。"""
        at = datetime(2026, 12, 24, tzinfo=UTC)
        plan = '{"plans":[{"number":1,"keywords":[],"variants":[]}]}'
        posts = [Post("BV1LvUszKEa7", "毁灭大专", 80000, 50000, author_id="42")]
        with (
            patch.object(uploads, "sync", return_value=uploads.Selection(
                discovery.discover([make_clip()], ()), 1, "投稿范围",
            )) as fetch,
            patch.object(cli.heat, "search", side_effect=[posts, source.SourceError("412"), posts]),
            patch.object(cli.llm, "generate", side_effect=[
                plan, plan, '{"candidates": [{"name":"新增"}]}', '{"plans":[]}',
            ]) as generate,
            redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.collect(self.db, observed_at=at, page_path=self.page_path), 0)
            for minutes, stage in ((1, "source"), (2, "llm"), (3, "llm")):
                when = at + timedelta(minutes=minutes)
                for _ in range(2):
                    code = cli.collect(self.db, observed_at=when, method="api", page_path=self.page_path)
                    self.assertEqual(code, 1)
                board = storage.load_board(self.db)
                self.assertEqual((board.source, board.failure_stage), ("uploaders", stage))
                self.assertEqual(board.candidates[0].posts, tuple(posts))
            self.assertEqual(fetch.call_count, 4)
            self.assertEqual(generate.call_count, 4)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM mentions").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 1)

    def test_filter_merge_and_render(self) -> None:
        """过滤普通内容、合并别名并渲染原帖链接与互动信号。"""
        posts = [
            Post("BV1NEWS", "某地发布最新通报", 900_000, 90_000),
            Post("BV2AD", "双十二优惠广告", 800_000, 80_000),
            Post("BV3AAA", "起初人们以为只是普通直播", 100_000, 60_000, "生活", "a1"),
            Post("BV4BBB", "起初人们还以为很快结束", 80_000, 40_000, "生活", "a2"),
            Post("BV5CCC", "你管这叫手工耿？", 5_000, 20, "生活", "a3"),
        ]
        at = datetime(2026, 12, 17, 8, 0, 1, 123456, tzinfo=UTC)
        code, out, err = self.run_collect(Mock(return_value=posts), at)
        board = storage.load_board(self.db)
        html = self.page_path.read_text(encoding="utf-8")

        self.assertEqual((code, err), (0, ""))
        self.assertEqual(board.observed_at, at)
        self.assertIn("原始条目: 5", out)
        self.assertIn("候选总数: 2（热梗 1，待确认 1）", out)
        self.assertEqual(
            [(c.meme.key, c.confirmed) for c in board.candidates],
            [("qichu-renmen-yiwei", True), ("ni-guan-zhe-jiao", False)],
        )
        self.assertEqual([p.bvid for p in board.candidates[0].posts], ["BV3AAA", "BV4BBB"])
        for bvid in ("BV3AAA", "BV4BBB", "BV5CCC"):
            self.assertIn(f"https://www.bilibili.com/video/{bvid}/", html)
        self.assertIn("60,000", html)
        self.assertNotIn("BV1NEWS", html)
        self.assertNotIn("BV2AD", html)

    def test_replay_same_and_older_observation(self) -> None:
        """同观测重放不重复写，旧回放不覆盖新榜，输出取库存榜统计。"""
        newer = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
        older = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        posts = [
            Post("BV1HOT", "左右为男", 100_000, 60_000, "生活", "a1"),
            Post("BV2WEAK", "你管这叫整活", 1_000, 10, "生活", "a2"),
        ]
        self.assertEqual(self.run_collect(Mock(return_value=posts), newer)[0], 0)
        replay_code, replay_out, _ = self.run_collect(
            Mock(return_value=[Post("BV3NEW", "起初人们以为会赢", 90_000, 70_000)]),
            newer,
        )
        older_code, older_out, _ = self.run_collect(
            Mock(return_value=[Post("BV4OLD", "起初人们以为", 99_000, 99_000)]),
            older,
        )
        board = storage.load_board(self.db)
        html = self.page_path.read_text(encoding="utf-8")

        self.assertEqual((replay_code, older_code), (0, 0))
        self.assertIn("候选总数: 2（热梗 1，待确认 1）", replay_out)
        self.assertIn("候选总数: 2（热梗 1，待确认 1）", older_out)
        self.assertEqual(board.observed_at, newer)
        self.assertEqual([c.meme.key for c in board.candidates], ["zuoyou-weinan", "ni-guan-zhe-jiao"])
        self.assertIn("左右为男", html)
        self.assertNotIn("起初人们以为…", html)
        counts = [
            self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("runs", "posts", "heat_snapshots")
        ]
        self.assertEqual(counts, [2, 3, 3])

    def test_failure_state_and_retention(self) -> None:
        """首次失败不写零快照；成功后的失败保留旧榜，后续成功恢复。"""
        fail_code, fail_out, fail_err = self.run_collect(
            Mock(side_effect=source.SourceError("HTTP 429 限流")),
            datetime(2026, 12, 17, 8, 30, tzinfo=UTC),
        )
        self.assertEqual((fail_code, fail_out), (1, ""))
        self.assertIn("HTTP 429 限流", fail_err)
        self.assertIn("尚无成功采集结果", fail_err)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 0)
        failed_html = self.page_path.read_text(encoding="utf-8")
        self.assertIn("最近一次采集失败", failed_html)
        self.assertNotIn("最近一次模型判断失败", failed_html)

        at9 = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        at10 = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
        at11 = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)
        old = Post("BV1OLD", "左右为男", 100_000, 60_000, "生活", "a1")
        self.assertEqual(self.run_collect(Mock(return_value=[old]), at9)[0], 0)
        recovered_html = self.page_path.read_text(encoding="utf-8")
        self.assertNotIn("最近一次采集失败", recovered_html)
        self.assertNotIn("最近一次模型判断失败", recovered_html)

        fail_code, _, fail_err = self.run_collect(
            Mock(side_effect=source.SourceError("HTTP 503 不可用")),
            at10,
        )
        board = storage.load_board(self.db)
        html = self.page_path.read_text(encoding="utf-8")
        self.assertEqual(fail_code, 1)
        self.assertIn("保留上次成功结果", fail_err)
        self.assertEqual((board.observed_at, board.failed_at), (at9, at10))
        self.assertEqual(board.candidates[0].posts[0].bvid, "BV1OLD")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 1)
        self.assertIn("最近一次采集失败", html)
        self.assertNotIn("最近一次模型判断失败", html)
        self.assertIn("左右为男", html)

        ok_code, ok_out, _ = self.run_collect(
            Mock(return_value=[Post("BV2NEW", "起初人们以为", 10_000, 100)]),
            at11,
        )
        board = storage.load_board(self.db)
        html = self.page_path.read_text(encoding="utf-8")
        self.assertEqual(ok_code, 0)
        self.assertIn("候选总数: 1（热梗 0，待确认 1）", ok_out)
        self.assertEqual(board.observed_at, at11)
        self.assertIsNone(board.failed_at)
        self.assertNotIn("最近一次采集失败", html)
        self.assertNotIn("最近一次模型判断失败", html)
        self.assertIn("起初人们以为…", html)

    def test_entry_uses_current_time_for_stale_and_time_after_fetch(self) -> None:
        """回灌旧观测时入口按真实当前时间标过期；缺省时间在抓取后获取。"""
        post = Post("BV1AAA", "左右为男", 100_000, 60_000, "生活", "a1")
        self.run_collect(Mock(return_value=[post]), datetime(2000, 1, 1, tzinfo=UTC))
        self.assertIn('role="status">数据已过期</span>', self.page_path.read_text(encoding="utf-8"))

        fixed_now = datetime(2026, 12, 17, 9, 30, 15, 123456, tzinfo=UTC)
        now_mock = Mock(return_value=fixed_now)

        def fetch() -> list[Post]:
            """确认抓取发生在读取当前时间之前。"""
            self.assertEqual(now_mock.call_count, 0)
            return [post]

        with patch.object(cli, "_utc_now", now_mock):
            code, _, _ = self.run_collect(Mock(side_effect=fetch), None)
        self.assertEqual(code, 0)
        self.assertEqual(now_mock.call_count, 1)
        self.assertEqual(storage.load_board(self.db).observed_at, fixed_now)

    def test_page_staleness_escape_and_render_command(self) -> None:
        """页面按显式 now 判过期、转义不可信文本，离线 render 不联网。"""
        observed_at = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)
        evil_post = Post('BV1"<x>&', "<script>alert(1)</script>", 1_000, 60_000)
        candidate = Candidate(
            Meme("escape", '<script>梗&"', "<img src=x onerror=1> & 解释"),
            (evil_post,),
            True,
        )
        board = Board(observed_at, (candidate,), 1)
        fresh = page.render_page(board, now=observed_at + timedelta(hours=1))
        stale = page.render_page(board, now=observed_at + timedelta(hours=7))
        self.assertIn('role="status" hidden>数据已过期', fresh)
        self.assertIn('role="status">数据已过期', stale)
        self.assertNotIn("<script>alert(1)</script>", fresh)
        self.assertNotIn("<img src=x", fresh)
        self.assertIn("&lt;script&gt;梗&amp;&quot;", fresh)
        self.assertIn("&lt;img src=x onerror=1&gt; &amp; 解释", fresh)
        self.assertIn('href="https://www.bilibili.com/video/BV1&quot;&lt;x&gt;&amp;/"', fresh)

        storage.save_success(self.db, observed_at, [evil_post], [candidate])
        self.page_path.unlink(missing_ok=True)
        with (
            patch.object(source, "fetch_posts", side_effect=AssertionError("不应联网")),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cli.render(self.db, page_path=self.page_path), 0)
        self.assertIn("&lt;script&gt;梗&amp;&quot;", self.page_path.read_text(encoding="utf-8"))

    def test_cli_default_rules_without_model_config(self) -> None:
        """临时工作目录无 .env 且无模型环境变量时默认规则并明确输出。"""
        posts = [Post("BV1RULE", "左右为男", 100_000, 60_000, "生活", "a1")]
        validate = Mock(side_effect=AssertionError("不应预检模型"))
        judge = Mock(side_effect=AssertionError("不应调用模型"))
        with (
            patch.dict(os.environ, {"MEMEPULSE_JUDGE": "api"}, clear=True),
            patch.object(cli.llm, "validate_config", validate),
            patch.object(cli.judge, "judge_posts", judge),
            patch.object(cli.source, "fetch_posts", Mock(return_value=posts)),
        ):
            code, out, err = self.run_main(["collect", "--source", "popular"])
        board = _file_board(self.db_path)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("筛选方式: 规则（rules，未调用模型）", out)
        self.assertEqual(board.method, "rules")
        self.assertEqual([c.meme.key for c in board.candidates], ["zuoyou-weinan"])
        self.assertIn("左右为男", self.page_path.read_text(encoding="utf-8"))
        validate.assert_not_called()
        judge.assert_not_called()

    def test_cli_auto_api_validates_before_database_and_source(self) -> None:
        """配置模型环境变量时默认 api，并在数据库和来源前完成预检。"""
        posts = [Post("BV1LLM", "周一电量失踪", 50_000, 30_000, "鬼畜", "a1")]
        candidate = Candidate(
            Meme("llm:周一电量失踪", "周一电量失踪", "形容周一没精神"),
            tuple(posts),
            False,
        )
        events: list[str] = []

        def validate() -> None:
            """记录配置预检调用。"""
            events.append("validate")

        def fetch() -> list[Post]:
            """记录来源抓取调用。"""
            events.append("fetch")
            return posts

        open_database = cli._open_database

        def open_database_tracked() -> sqlite3.Connection:
            """记录实际打开数据库的时机。"""
            events.append("db")
            return open_database()

        def judge_call(
            items: list[Post],
            *,
            known: tuple[Meme, ...],
        ) -> list[Candidate]:
            """记录模型判断调用并核对输入。"""
            events.append("judge")
            self.assertEqual(items, posts)
            self.assertEqual(known, ())
            return [candidate]

        env = {
            "MEMEPULSE_BASE_URL": "https://example.invalid/v1",
            "MEMEPULSE_MODEL": "demo-model",
            "MEMEPULSE_API_KEY": "test-key",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(cli, "_open_database", open_database_tracked),
            patch.object(cli.llm, "validate_config", validate),
            patch.object(cli.source, "fetch_posts", fetch),
            patch.object(cli.judge, "judge_posts", side_effect=judge_call),
        ):
            code, out, err = self.run_main(["collect", "--source", "popular"])
        board = _file_board(self.db_path)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(events, ["validate", "db", "fetch", "judge"])
        self.assertIn("筛选方式: 模型 API（api）", out)
        self.assertEqual(board.method, "api")
        self.assertEqual(board.candidates, (candidate,))
        html = self.page_path.read_text(encoding="utf-8")
        self.assertIn("周一电量失踪", html)
        self.assertIn("形容周一没精神", html)
        self.assertIn("https://www.bilibili.com/video/BV1LLM/", html)

    def test_cli_partial_config_fails_before_database_and_source(self) -> None:
        """只配置部分模型变量时明确报错，不静默回退规则，也不写库或页面。"""
        open_db = Mock(side_effect=AssertionError("不应打开数据库"))
        fetch = Mock(side_effect=AssertionError("不应抓取来源"))
        with (
            patch.dict(os.environ, {"MEMEPULSE_API_KEY": "test-key"}, clear=True),
            patch.object(cli, "_open_database", open_db),
            patch.object(cli.source, "fetch_posts", fetch),
        ):
            code, out, err = self.run_main(["collect"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("模型配置错误", err)
        self.assertIn("MEMEPULSE_BASE_URL", err)
        self.assertIn("MEMEPULSE_MODEL", err)
        self.assertIn("MEMEPULSE_API_KEY", err)
        self.assertIn(".env", err)
        self.assertIn("--judge rules", err)
        open_db.assert_not_called()
        fetch.assert_not_called()
        self.assertFalse(self.db_path.exists())
        self.assertFalse(self.page_path.exists())

    def test_cli_explicit_api_requires_valid_config_before_io(self) -> None:
        """显式 api 缺配置时预检失败，非零退出且不访问数据库和来源。"""
        validate = Mock(
            side_effect=cli.llm.ModelError(
                "缺少 MEMEPULSE_BASE_URL、MEMEPULSE_MODEL、MEMEPULSE_API_KEY"
            )
        )
        has_config = Mock(side_effect=AssertionError("显式 api 不应调用 has_config"))
        open_db = Mock(side_effect=AssertionError("不应打开数据库"))
        fetch = Mock(side_effect=AssertionError("不应抓取来源"))
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(cli, "_open_database", open_db),
            patch.object(cli.llm, "has_config", has_config),
            patch.object(cli.llm, "validate_config", validate),
            patch.object(cli.source, "fetch_posts", fetch),
        ):
            code, out, err = self.run_main(["collect", "--judge", "api"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("MEMEPULSE_BASE_URL", err)
        self.assertIn(".env", err)
        self.assertIn("--judge rules", err)
        has_config.assert_not_called()
        validate.assert_called_once_with()
        open_db.assert_not_called()
        fetch.assert_not_called()
        self.assertFalse(self.db_path.exists())
        self.assertFalse(self.page_path.exists())

    def test_cli_explicit_rules_ignores_model_config(self) -> None:
        """显式 rules 不读取模型配置，即使环境中配置了模型变量。"""
        posts = [Post("BV1RULE", "左右为男", 100_000, 60_000, "生活", "a1")]
        has_config = Mock(side_effect=AssertionError("显式 rules 不应读取模型配置"))
        validate = Mock(side_effect=AssertionError("不应预检模型"))
        judge = Mock(side_effect=AssertionError("不应调用模型"))
        env = {
            "MEMEPULSE_BASE_URL": "https://example.invalid/v1",
            "MEMEPULSE_MODEL": "demo-model",
            "MEMEPULSE_API_KEY": "test-key",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(cli.llm, "has_config", has_config),
            patch.object(cli.llm, "validate_config", validate),
            patch.object(cli.judge, "judge_posts", judge),
            patch.object(cli.source, "fetch_posts", Mock(return_value=posts)),
        ):
            code, out, err = self.run_main(["collect", "--source", "popular", "--judge", "rules"])
        board = _file_board(self.db_path)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("筛选方式: 规则（rules，未调用模型）", out)
        self.assertEqual(board.method, "rules")
        has_config.assert_not_called()
        validate.assert_not_called()
        judge.assert_not_called()

    def test_cli_rejects_removed_codex_option(self) -> None:
        """已取消的 codex 选项被参数解析拒绝，不打开数据库。"""
        open_db = Mock(side_effect=AssertionError("不应打开数据库"))
        with (
            chdir(self.work_dir),
            patch.object(cli, "_open_database", open_db),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as raised,
        ):
            cli.main(["collect", "--judge", "codex"])
        self.assertEqual(raised.exception.code, 2)
        open_db.assert_not_called()

    def test_cli_render_skips_model_config_and_source(self) -> None:
        """render 命令不读取模型配置，也不调用模型或来源。"""
        observed_at = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
        post = Post("BV1RENDER", "左右为男", 100_000, 60_000, "生活", "a1")
        candidate = Candidate(Meme("zuoyou-weinan", "左右为男"), (post,), True)
        connection = sqlite3.connect(self.db_path)
        storage.initialize(connection)
        storage.save_success(connection, observed_at, [post], [candidate], method="rules")
        connection.close()

        validate = Mock(side_effect=AssertionError("不应预检模型"))
        has_config = Mock(side_effect=AssertionError("不应读取模型配置"))
        fetch = Mock(side_effect=AssertionError("不应访问来源"))
        judge = Mock(side_effect=AssertionError("不应调用模型"))
        env = {
            "MEMEPULSE_BASE_URL": "https://example.invalid/v1",
            "MEMEPULSE_MODEL": "demo-model",
            "MEMEPULSE_API_KEY": "test-key",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(cli.llm, "has_config", has_config),
            patch.object(cli.llm, "validate_config", validate),
            patch.object(cli.source, "fetch_posts", fetch),
            patch.object(cli.judge, "judge_posts", judge),
        ):
            code, out, err = self.run_main(["render"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("已重新渲染页面", out)
        self.assertIn("左右为男", self.page_path.read_text(encoding="utf-8"))
        has_config.assert_not_called()
        validate.assert_not_called()
        fetch.assert_not_called()
        judge.assert_not_called()

    def test_cli_has_config_error_fails_before_database_and_source(self) -> None:
        """自动选择读取配置抛 ModelError 时退出 2，不访问数据库和来源。"""
        has_config = Mock(side_effect=cli.llm.ModelError("读取 .env 失败"))
        validate = Mock(side_effect=AssertionError("配置读取失败后不应继续校验"))
        open_db = Mock(side_effect=AssertionError("不应打开数据库"))
        fetch = Mock(side_effect=AssertionError("不应抓取来源"))
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(cli, "_open_database", open_db),
            patch.object(cli.llm, "has_config", has_config),
            patch.object(cli.llm, "validate_config", validate),
            patch.object(cli.source, "fetch_posts", fetch),
        ):
            code, out, err = self.run_main(["collect"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("模型配置错误", err)
        self.assertIn("读取 .env 失败", err)
        self.assertIn(".env", err)
        self.assertIn("--judge rules", err)
        has_config.assert_called_once_with()
        validate.assert_not_called()
        open_db.assert_not_called()
        fetch.assert_not_called()
        self.assertFalse(self.db_path.exists())
        self.assertFalse(self.page_path.exists())

    def test_cli_dotenv_auto_api_in_temp_working_directory(self) -> None:
        """临时工作目录中的 .env 可自动选择 api，且不读取仓库根目录配置。"""
        (self.work_dir / ".env").write_text(
            "MEMEPULSE_BASE_URL=https://example.invalid/v1\n"
            "MEMEPULSE_MODEL=demo-model\n"
            "MEMEPULSE_API_KEY=test-key\n",
            encoding="utf-8",
        )
        posts = [Post("BV1DOTENV", "周一电量失踪", 50_000, 30_000, "鬼畜", "a1")]
        candidate = Candidate(Meme("llm:周一电量失踪", "周一电量失踪"), tuple(posts), False)
        validate = Mock()
        judge = Mock(return_value=[candidate])
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(cli.llm, "validate_config", validate),
            patch.object(cli.source, "fetch_posts", Mock(return_value=posts)),
            patch.object(cli.judge, "judge_posts", judge),
        ):
            code, out, err = self.run_main(["collect", "--source", "popular"])
        board = _file_board(self.db_path)
        self.assertEqual((code, err), (0, ""))
        validate.assert_called_once_with()
        self.assertIn("筛选方式: 模型 API（api）", out)
        self.assertEqual(board.method, "api")
        self.assertEqual(board.candidates, (candidate,))
        judge.assert_called_once()

    def test_api_collect_discovers_new_meme_with_known_history(self) -> None:
        """API 分支传入历史词条，并保存模型发现的新梗与筛选方式。"""
        old_time = datetime(2026, 12, 17, 8, 0, tzinfo=UTC)
        new_time = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        old_post = Post("BV1OLD", "左右为男", 100_000, 60_000, "生活", "a1")
        old_candidate = Candidate(
            Meme("zuoyou-weinan", "左右为男", "旧解释"),
            (old_post,),
            True,
        )
        storage.save_success(self.db, old_time, [old_post], [old_candidate], method="rules")
        expected_known = storage.known_memes(self.db)
        new_posts = [
            Post("BV1NEW1", "周一电量失踪", 20_000, 15_000, "鬼畜", "a2"),
            Post("BV1NEW2", "又是周一电量失踪", 18_000, 12_000, "鬼畜", "a3"),
        ]
        new_candidate = Candidate(
            Meme("llm:周一电量失踪", "周一电量失踪", ""),
            tuple(new_posts),
            False,
        )
        judge_mock = Mock(return_value=[new_candidate])
        rules_mock = Mock(side_effect=AssertionError("API 模式不应回退规则"))
        with (
            patch.object(cli.judge, "judge_posts", judge_mock),
            patch.object(cli.rules, "rank_posts", rules_mock),
        ):
            code, out, err = self.run_collect(
                Mock(return_value=new_posts),
                new_time,
                method="api",
            )
        board = storage.load_board(self.db)
        html = self.page_path.read_text(encoding="utf-8")
        run = self.db.execute(
            "SELECT method, succeeded, raw_count FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual((code, err), (0, ""))
        judge_mock.assert_called_once_with(new_posts, known=expected_known)
        rules_mock.assert_not_called()
        self.assertEqual(board.method, "api")
        self.assertEqual(board.observed_at, new_time)
        self.assertEqual([c.meme.key for c in board.candidates], ["llm:周一电量失踪"])
        self.assertEqual(run, ("api", 1, 2))
        self.assertIn("筛选方式: 模型 API（api）", out)
        self.assertIn("周一电量失踪", html)
        self.assertIn("https://www.bilibili.com/video/BV1NEW1/", html)

    def test_duplicate_explicit_observation_skips_model_and_snapshots(self) -> None:
        """相同显式观测重放不重复抓取、调用模型或写快照，保留存量统计输出。"""
        at = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        posts = [Post("BV1API", "左右为男", 100_000, 60_000, "生活", "a1")]
        candidate = Candidate(Meme("llm:左右为男", "左右为男", "解释"), tuple(posts), True)
        judge_mock = Mock(return_value=[candidate])
        fetch_mock = Mock(return_value=posts)
        replay_fetch = Mock(side_effect=AssertionError("重复观测不应再次抓取"))
        with patch.object(cli.judge, "judge_posts", judge_mock):
            first = self.run_collect(fetch_mock, at, method="api")
            second = self.run_collect(replay_fetch, at, method="api")
        board = storage.load_board(self.db)
        self.assertEqual((first[0], second[0]), (0, 0))
        self.assertEqual((first[2], second[2]), ("", ""))
        self.assertIn("候选总数: 1（热梗 1，待确认 0）", second[1])
        judge_mock.assert_called_once_with(posts, known=())
        fetch_mock.assert_called_once_with()
        replay_fetch.assert_not_called()
        self.assertEqual(board.method, "api")
        counts = [
            self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("runs", "heat_snapshots")
        ]
        self.assertEqual(counts, [1, 1])

    def test_duplicate_current_observation_skips_model_after_fetch(self) -> None:
        """缺省观测时间时先抓取再判重，同一时刻不重复调用模型或写快照。"""
        at = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        posts = [Post("BV1API", "左右为男", 100_000, 60_000, "生活", "a1")]
        candidate = Candidate(Meme("llm:左右为男", "左右为男"), tuple(posts), True)
        judge_mock = Mock(return_value=[candidate])
        fetch_mock = Mock(return_value=posts)
        with (
            patch.object(cli, "_utc_now", Mock(return_value=at)),
            patch.object(cli.judge, "judge_posts", judge_mock),
        ):
            first = self.run_collect(fetch_mock, None, method="api")
            second = self.run_collect(fetch_mock, None, method="api")
        self.assertEqual((first[0], second[0]), (0, 0))
        self.assertIn("候选总数: 1（热梗 1，待确认 0）", second[1])
        self.assertEqual(fetch_mock.call_count, 2)
        self.assertEqual(judge_mock.call_count, 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 1)

    def test_failed_observation_replay_is_nonzero_without_retry(self) -> None:
        """已失败的观测重放不得报成功，也不重复调用模型或写快照。"""
        at = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        posts = [Post("BV1BAD", "测试梗", 1_000, 100)]
        judge_mock = Mock(side_effect=cli.llm.ModelError("模型返回不是合法 JSON"))
        with patch.object(cli.judge, "judge_posts", judge_mock):
            first = self.run_collect(Mock(return_value=posts), at, method="api")
        replay_judge = Mock(side_effect=AssertionError("失败重放不应再次调用模型"))
        replay_fetch = Mock(side_effect=AssertionError("失败重放不应再次抓取"))
        with patch.object(cli.judge, "judge_posts", replay_judge):
            second = self.run_collect(replay_fetch, at, method="api")
        board = storage.load_board(self.db)
        failure = self.db.execute(
            "SELECT succeeded, raw_count, method, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(first[0], 1)
        self.assertIn("模型判断失败: 模型返回不是合法 JSON", first[2])
        self.assertEqual(second[0], 1)
        self.assertEqual(second[1], "")
        self.assertIn("已有失败记录", second[2])
        self.assertEqual(failure, (0, 1, "api", "llm"))
        self.assertIsNone(board.observed_at)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 0)
        html = self.page_path.read_text(encoding="utf-8")
        self.assertIn("最近一次模型判断失败", html)
        self.assertNotIn("最近一次采集失败", html)
        self.assertEqual(judge_mock.call_count, 1)
        replay_judge.assert_not_called()
        replay_fetch.assert_not_called()

    def test_model_failure_keeps_old_board_and_snapshots(self) -> None:
        """模型失败记录 llm 阶段与原始条数，保留旧榜及已有快照，不回退规则。"""
        old_time = datetime(2026, 12, 17, 8, 0, tzinfo=UTC)
        fail_time = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        old_post = Post("BV1OLD", "左右为男", 100_000, 60_000, "生活", "a1")
        old_candidate = Candidate(
            Meme("zuoyou-weinan", "左右为男", "旧解释"),
            (old_post,),
            True,
        )
        storage.save_success(self.db, old_time, [old_post], [old_candidate], method="rules")
        new_posts = [
            Post("BV1FAIL1", "新梗一", 20_000, 10_000, "生活", "a2"),
            Post("BV1FAIL2", "新梗二", 18_000, 9_000, "生活", "a3"),
        ]
        judge_mock = Mock(side_effect=cli.llm.ModelError("模型调用超时"))
        rules_mock = Mock(side_effect=AssertionError("模型失败不应回退规则"))
        with (
            patch.object(cli.judge, "judge_posts", judge_mock),
            patch.object(cli.rules, "rank_posts", rules_mock),
        ):
            code, out, err = self.run_collect(
                Mock(return_value=new_posts),
                fail_time,
                method="api",
            )
        board = storage.load_board(self.db)
        html = self.page_path.read_text(encoding="utf-8")
        failure = self.db.execute(
            "SELECT succeeded, raw_count, method, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("模型判断失败: 模型调用超时", err)
        self.assertIn("保留上次成功结果", err)
        self.assertEqual(failure, (0, 2, "api", "llm"))
        self.assertEqual((board.observed_at, board.failed_at), (old_time, fail_time))
        self.assertEqual(board.failure_stage, "llm")
        self.assertEqual(board.method, "rules")
        self.assertEqual([c.meme.key for c in board.candidates], ["zuoyou-weinan"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 1)
        self.assertIn("左右为男", html)
        self.assertNotIn("BV1FAIL1", html)
        self.assertIn("最近一次模型判断失败", html)
        self.assertNotIn("最近一次采集失败", html)
        rules_mock.assert_not_called()
        self.assertEqual(judge_mock.call_count, 1)

    def test_source_failure_records_source_stage_and_zero_raw_count(self) -> None:
        """来源失败记录 source 阶段和 0 条原始数据，保留旧榜与旧快照。"""
        old_time = datetime(2026, 12, 17, 8, 0, tzinfo=UTC)
        fail_time = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        old_post = Post("BV1OLD", "左右为男", 100_000, 60_000, "生活", "a1")
        old_candidate = Candidate(Meme("zuoyou-weinan", "左右为男"), (old_post,), True)
        storage.save_success(self.db, old_time, [old_post], [old_candidate], method="rules")
        judge_mock = Mock(side_effect=AssertionError("来源失败不应调用模型"))
        with patch.object(cli.judge, "judge_posts", judge_mock):
            code, out, err = self.run_collect(
                Mock(side_effect=source.SourceError("HTTP 503 不可用")),
                fail_time,
                method="api",
            )
        failure = self.db.execute(
            "SELECT succeeded, raw_count, method, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        board = storage.load_board(self.db)
        html = self.page_path.read_text(encoding="utf-8")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("采集失败: HTTP 503 不可用", err)
        self.assertNotIn("模型判断失败", err)
        self.assertEqual(failure, (0, 0, "api", "source"))
        self.assertEqual((board.observed_at, board.failed_at), (old_time, fail_time))
        self.assertEqual(board.failure_stage, "source")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 1)
        self.assertIn("最近一次采集失败", html)
        self.assertNotIn("最近一次模型判断失败", html)
        judge_mock.assert_not_called()

    def test_older_backfill_prints_actual_board_method(self) -> None:
        """补录旧观测不覆盖新榜，终端筛选方式取实际展示榜单的 method。"""
        newer = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
        older = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        new_posts = [Post("BV1API", "左右为男", 100_000, 60_000, "生活", "a1")]
        new_candidate = Candidate(Meme("llm:左右为男", "左右为男"), tuple(new_posts), True)
        with patch.object(cli.judge, "judge_posts", Mock(return_value=[new_candidate])):
            first = self.run_collect(Mock(return_value=new_posts), newer, method="api")
        old_post = Post("BV1OLD", "起初人们以为", 10_000, 100, "生活", "a2")
        older_result = self.run_collect(Mock(return_value=[old_post]), older, method="rules")
        board = storage.load_board(self.db)
        self.assertEqual((first[0], older_result[0]), (0, 0))
        self.assertIn("筛选方式: 模型 API（api）", older_result[1])
        self.assertNotIn("筛选方式: 规则", older_result[1])
        self.assertEqual(board.observed_at, newer)
        self.assertEqual(board.method, "api")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
