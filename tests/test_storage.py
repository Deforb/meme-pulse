"""SQLite 存储层固定样例测试。"""

from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from memepulse.models import Candidate, Meme, Post
from memepulse.storage import (
    initialize,
    known_memes,
    load_board,
    run_succeeded,
    save_failure,
    save_success,
)

_LEGACY_SCHEMA: tuple[str, ...] = (
    """
    CREATE TABLE posts (
        bvid TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        category TEXT NOT NULL,
        author_id TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE memes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        explanation TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        succeeded INTEGER NOT NULL CHECK (succeeded IN (0, 1)),
        raw_count INTEGER NOT NULL CHECK (raw_count >= 0),
        error TEXT NOT NULL DEFAULT '',
        UNIQUE (platform, observed_at)
    )
    """,
    """
    CREATE TABLE heat_snapshots (
        run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        meme_id INTEGER NOT NULL REFERENCES memes(id),
        bvid TEXT NOT NULL REFERENCES posts(bvid),
        views INTEGER NOT NULL,
        likes INTEGER NOT NULL,
        candidate_position INTEGER NOT NULL,
        post_position INTEGER NOT NULL,
        confirmed INTEGER NOT NULL CHECK (confirmed IN (0, 1)),
        PRIMARY KEY (run_id, meme_id, bvid)
    )
    """,
)


def _post(
    bvid: str,
    title: str,
    *,
    views: int = 1000,
    likes: int = 100,
    category: str = "游戏",
    author_id: str = "author-1",
) -> Post:
    """构造固定样例原帖。

    Args:
        bvid: 视频 BV 号。
        title: 视频标题。
        views: 播放量。
        likes: 点赞量。
        category: 分区名称。
        author_id: 作者 ID。

    Returns:
        构造好的原帖对象。
    """
    return Post(
        bvid=bvid,
        title=title,
        views=views,
        likes=likes,
        category=category,
        author_id=author_id,
    )


class StorageTestCase(unittest.TestCase):
    """验证幂等、历史快照、失败恢复、空榜与事务回滚。"""

    def setUp(self) -> None:
        """为每个测试创建独立的内存数据库。"""
        self.connection = sqlite3.connect(":memory:")
        initialize(self.connection)

    def tearDown(self) -> None:
        """关闭测试数据库连接。"""
        self.connection.close()

    def test_save_success_persists_board_and_stable_posts(self) -> None:
        """成功批次应保存原帖、候选顺序、确认状态与快照关联。"""
        observed_at = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        hot_post = _post("BV1HOT", "热梗一", views=9000, likes=900, author_id="up-1")
        second_post = _post("BV1SEC", "热梗二", views=8000, likes=800)
        news_post = _post("BV1NEWS", "普通新闻", views=7000, likes=70, category="资讯")
        candidates = [
            Candidate(
                meme=Meme(key="meme-hot", name="热梗一", explanation="一句话解释"),
                posts=(hot_post, second_post),
                confirmed=True,
            ),
            Candidate(
                meme=Meme(key="meme-pending", name="待确认梗"),
                posts=(second_post,),
                confirmed=False,
            ),
        ]

        created = save_success(
            self.connection,
            observed_at,
            [hot_post, second_post, news_post],
            candidates,
        )
        board = load_board(self.connection)

        self.assertTrue(created)
        self.assertEqual(self.connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(board.observed_at, observed_at)
        self.assertEqual(board.raw_count, 3)
        self.assertIsNone(board.failed_at)
        self.assertEqual([item.meme.key for item in board.candidates], ["meme-hot", "meme-pending"])
        self.assertEqual([item.meme.name for item in board.candidates], ["热梗一", "待确认梗"])
        self.assertEqual(board.candidates[0].meme.explanation, "一句话解释")
        self.assertEqual(board.candidates[0].posts, (hot_post, second_post))
        self.assertTrue(board.candidates[0].confirmed)
        self.assertEqual(board.candidates[1].posts, (second_post,))
        self.assertFalse(board.candidates[1].confirmed)

        posts = self.connection.execute(
            "SELECT bvid, title, url, category, author_id FROM posts ORDER BY bvid"
        ).fetchall()
        self.assertEqual(len(posts), 3)
        self.assertIn(("BV1HOT", "热梗一", hot_post.url, "游戏", "up-1"), posts)
        snapshots = self.connection.execute(
            """
            SELECT bvid, views, likes, candidate_position, post_position, confirmed
            FROM heat_snapshots
            ORDER BY candidate_position, post_position
            """
        ).fetchall()
        self.assertEqual(
            snapshots,
            [
                ("BV1HOT", 9000, 900, 0, 0, 1),
                ("BV1SEC", 8000, 800, 0, 1, 1),
                ("BV1SEC", 8000, 800, 1, 0, 0),
            ],
        )

    def test_same_observation_is_idempotent(self) -> None:
        """同平台同观测时间重跑不新增记录，也不改写已有数据。"""
        observed_at = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        first_post = _post("BV1AAA", "原始标题", views=1000, likes=100)
        first_candidate = Candidate(
            meme=Meme(key="meme-a", name="梗 A", explanation="原解释"),
            posts=(first_post,),
            confirmed=True,
        )
        self.assertTrue(save_success(self.connection, observed_at, [first_post], [first_candidate]))

        same_instant = observed_at.astimezone(timezone(timedelta(hours=8)))
        changed_post = _post("BV1BBB", "改写标题", views=1, likes=1)
        changed_candidate = Candidate(
            meme=Meme(key="meme-b", name="梗 B"),
            posts=(changed_post,),
            confirmed=False,
        )
        created = save_success(
            self.connection,
            same_instant,
            [changed_post],
            [changed_candidate],
        )
        board = load_board(self.connection)

        self.assertFalse(created)
        self.assertEqual(board.observed_at, observed_at)
        self.assertEqual([item.meme.key for item in board.candidates], ["meme-a"])
        self.assertEqual(board.candidates[0].meme.explanation, "原解释")
        self.assertEqual(board.candidates[0].posts[0].title, "原始标题")
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM memes").fetchone()[0], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 1)

    def test_new_observation_keeps_snapshots_and_updates_stable_post(self) -> None:
        """不同观测应为同一原帖追加新快照，且不复制原帖或旧快照。"""
        first_time = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        second_time = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        first_post = _post("BV1AAA", "旧标题", views=1000, likes=100)
        second_post = _post("BV1AAA", "新标题", views=2500, likes=300)
        candidate = Candidate(
            meme=Meme(key="meme-a", name="梗 A", explanation="解释"),
            posts=(first_post,),
            confirmed=True,
        )
        updated_candidate = Candidate(
            meme=Meme(key="meme-a", name="梗 A", explanation=""),
            posts=(second_post,),
            confirmed=False,
        )

        self.assertTrue(save_success(self.connection, first_time, [first_post], [candidate]))
        self.assertTrue(save_success(self.connection, second_time, [second_post], [updated_candidate]))
        board = load_board(self.connection)

        self.assertEqual(board.observed_at, second_time)
        self.assertEqual(board.candidates[0].meme.explanation, "")
        self.assertEqual(board.candidates[0].posts[0].views, 2500)
        self.assertFalse(board.candidates[0].confirmed)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 1)
        self.assertEqual(
            self.connection.execute("SELECT title FROM posts WHERE bvid = 'BV1AAA'").fetchone()[0],
            "新标题",
        )
        snapshots = self.connection.execute(
            """
            SELECT runs.observed_at, heat_snapshots.views, heat_snapshots.likes
            FROM heat_snapshots
            JOIN runs ON runs.id = heat_snapshots.run_id
            ORDER BY runs.observed_at
            """
        ).fetchall()
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0][1:], (1000, 100))
        self.assertEqual(snapshots[1][1:], (2500, 300))

    def test_older_batch_does_not_override_newer_board(self) -> None:
        """后补录的旧批次不应覆盖较新批次的榜单与元数据。"""
        newer_time = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        older_time = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        newer_post = _post("BV1NEW", "新梗标题", views=3000, likes=300)
        older_post = _post("BV1OLD", "旧梗标题", views=100, likes=10)
        newer_candidate = Candidate(
            meme=Meme(key="meme-a", name="新名称", explanation="新解释"),
            posts=(newer_post,),
            confirmed=True,
        )
        older_candidate = Candidate(
            meme=Meme(key="meme-a", name="旧名称", explanation="旧解释"),
            posts=(older_post,),
            confirmed=True,
        )

        self.assertTrue(save_success(self.connection, newer_time, [newer_post], [newer_candidate]))
        self.assertTrue(save_success(self.connection, older_time, [older_post], [older_candidate]))
        board = load_board(self.connection)

        self.assertEqual(board.observed_at, newer_time)
        self.assertEqual(board.candidates[0].meme.name, "新名称")
        self.assertEqual(board.candidates[0].meme.explanation, "新解释")
        self.assertEqual([post.bvid for post in board.candidates[0].posts], ["BV1NEW"])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 2)

    def test_failure_without_history_and_after_success(self) -> None:
        """失败应区分无历史与保留旧榜，后续成功应消除旧失败告警。"""
        first_failure = datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc)
        success_time = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        second_failure = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        recovery_time = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        post = _post("BV1AAA", "梗", views=100, likes=10)
        candidate = Candidate(
            meme=Meme(key="meme-a", name="梗 A"),
            posts=(post,),
            confirmed=True,
        )

        save_failure(self.connection, first_failure, "接口超时")
        failed_board = load_board(self.connection)
        self.assertIsNone(failed_board.observed_at)
        self.assertEqual(failed_board.candidates, ())
        self.assertEqual(failed_board.raw_count, 0)
        self.assertEqual(failed_board.failed_at, first_failure)

        self.assertTrue(save_success(self.connection, success_time, [post], [candidate]))
        save_failure(self.connection, second_failure, "HTTP 429")
        save_failure(self.connection, second_failure, "重复失败")
        stale_board = load_board(self.connection)
        self.assertEqual(stale_board.observed_at, success_time)
        self.assertEqual(stale_board.failed_at, second_failure)
        self.assertEqual(stale_board.candidates[0].posts[0].views, 100)

        recovered_post = _post("BV1AAA", "梗", views=200, likes=20)
        recovered_candidate = Candidate(
            meme=Meme(key="meme-a", name="梗 A"),
            posts=(recovered_post,),
            confirmed=True,
        )
        self.assertTrue(
            save_success(self.connection, recovery_time, [recovered_post], [recovered_candidate])
        )
        recovered_board = load_board(self.connection)

        self.assertEqual(recovered_board.observed_at, recovery_time)
        self.assertIsNone(recovered_board.failed_at)
        self.assertEqual(recovered_board.candidates[0].posts[0].views, 200)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 4)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 2)

    def test_empty_candidate_success_is_distinguishable(self) -> None:
        """空候选成功应保留观测时间与原始条数，并消除旧失败告警。"""
        failed_time = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        success_time = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        posts = [_post("BV1NEWS1", "普通新闻一"), _post("BV1NEWS2", "普通新闻二")]

        save_failure(self.connection, failed_time, "网络错误")
        self.assertTrue(save_success(self.connection, success_time, posts, []))
        board = load_board(self.connection)

        self.assertEqual(board.observed_at, success_time)
        self.assertEqual(board.candidates, ())
        self.assertEqual(board.raw_count, 2)
        self.assertIsNone(board.failed_at)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 2)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0], 0)

    def test_save_success_rolls_back_on_snapshot_error(self) -> None:
        """写入快照中途失败时整批回滚，不留下半成品。"""
        observed_at = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        post = _post("BV1AAA", "梗")
        candidate = Candidate(
            meme=Meme(key="meme-a", name="梗 A"),
            posts=(post,),
            confirmed=True,
        )
        self.connection.execute(
            """
            CREATE TRIGGER reject_snapshot
            BEFORE INSERT ON heat_snapshots
            BEGIN
                SELECT RAISE(ABORT, 'snapshot insert blocked');
            END
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            save_success(self.connection, observed_at, [post], [candidate])

        for table in ("runs", "posts", "memes", "heat_snapshots"):
            count = self.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            self.assertEqual(count, 0, table)

    def test_foreign_keys_and_timezone_validation(self) -> None:
        """外键应拒绝悬空快照，缺少时区的时间应被拒绝。"""
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute(
                """
                INSERT INTO heat_snapshots (
                    run_id, meme_id, bvid, views, likes,
                    candidate_position, post_position, confirmed
                ) VALUES (1, 1, 'BV1MISSING', 1, 1, 0, 0, 1)
                """
            )
        with self.assertRaises(ValueError):
            save_failure(self.connection, datetime(2026, 12, 17, 8, 0), "错误")
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_initialize_migrates_legacy_database_and_keeps_data(self) -> None:
        """旧库迁移应保留数据，旧成功归为 rules，旧失败归为 source。"""
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        for statement in _LEGACY_SCHEMA:
            connection.execute(statement)
        connection.executemany(
            """
            INSERT INTO runs (platform, observed_at, succeeded, raw_count, error)
            VALUES ('bilibili', ?, ?, ?, ?)
            """,
            [
                ("2026-12-17T08:00:00.000000+00:00", 0, 0, "HTTP 503"),
                ("2026-12-17T09:00:00.000000+00:00", 1, 1, ""),
            ],
        )
        connection.execute(
            """
            INSERT INTO posts (bvid, title, url, category, author_id)
            VALUES ('BV1OLD', '左右为男', 'https://www.bilibili.com/video/BV1OLD/', '生活', 'up-1')
            """
        )
        connection.execute(
            """
            INSERT INTO memes (key, name, explanation)
            VALUES ('zuoyou-weinan', '左右为男', '旧解释')
            """
        )
        connection.execute(
            """
            INSERT INTO heat_snapshots (
                run_id, meme_id, bvid, views, likes,
                candidate_position, post_position, confirmed
            ) VALUES (2, 1, 'BV1OLD', 900, 90, 0, 0, 1)
            """
        )
        connection.commit()

        initialize(connection)
        initialize(connection)
        changes_after_migration = connection.total_changes
        initialize(connection)
        self.assertEqual(connection.total_changes, changes_after_migration)

        board = load_board(connection)
        self.assertEqual(board.observed_at, datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc))
        self.assertEqual(board.source, "popular")
        self.assertEqual(board.method, "rules")
        self.assertIsNone(board.failed_at)
        self.assertEqual(board.failure_stage, "")
        self.assertEqual(board.candidates[0].meme.explanation, "旧解释")
        self.assertEqual(board.candidates[0].posts[0].bvid, "BV1OLD")

        rows = connection.execute(
            "SELECT succeeded, method, failure_stage FROM runs ORDER BY id"
        ).fetchall()
        self.assertEqual(rows, [(0, "rules", "source"), (1, "rules", "")])
        self.assertEqual(
            connection.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0],
            1,
        )
        self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_method_attribution_and_llm_failure_keeps_old_board(self) -> None:
        """成功批次应记录 API 方式，模型失败应保留旧榜并标明阶段。"""
        success_time = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        failure_time = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        recovery_time = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        post = _post("BV1AAA", "左右为男", views=1000, likes=100)
        candidate = Candidate(
            meme=Meme(key="zuoyou-weinan", name="左右为男"),
            posts=(post,),
            confirmed=True,
        )

        self.assertTrue(
            save_success(
                self.connection,
                success_time,
                [post],
                [candidate],
                method="api",
            )
        )
        save_failure(
            self.connection,
            failure_time,
            "模型返回格式错误",
            stage="llm",
            method="api",
            raw_count=120,
        )
        board = load_board(self.connection)

        self.assertEqual(board.observed_at, success_time)
        self.assertEqual(board.method, "api")
        self.assertEqual(board.failed_at, failure_time)
        self.assertEqual(board.failure_stage, "llm")
        self.assertEqual(board.candidates[0].meme.key, "zuoyou-weinan")
        self.assertEqual(board.candidates[0].posts[0].likes, 100)

        recovered_post = _post("BV1BBB", "速趴赛亚人", views=2000, likes=200)
        recovered_candidate = Candidate(
            meme=Meme(key="supa-saiyaren", name="速趴赛亚人", explanation="新解释"),
            posts=(recovered_post,),
            confirmed=False,
        )
        self.assertTrue(
            save_success(
                self.connection,
                recovery_time,
                [recovered_post],
                [recovered_candidate],
                method="api",
            )
        )
        recovered = load_board(self.connection)

        self.assertEqual(recovered.observed_at, recovery_time)
        self.assertEqual(recovered.method, "api")
        self.assertIsNone(recovered.failed_at)
        self.assertEqual(recovered.failure_stage, "")
        self.assertEqual(
            self.connection.execute(
                "SELECT method, failure_stage, raw_count FROM runs ORDER BY id"
            ).fetchall(),
            [("api", "", 1), ("api", "llm", 120), ("api", "", 1)],
        )

    def test_same_observation_keeps_original_method_and_failure(self) -> None:
        """同一观测重跑不应改写已有成功方式或失败阶段。"""
        observed_at = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        post = _post("BV1AAA", "梗")
        candidate = Candidate(
            meme=Meme(key="meme-a", name="梗 A"),
            posts=(post,),
            confirmed=True,
        )

        self.assertTrue(save_success(self.connection, observed_at, [post], [candidate]))
        self.assertFalse(
            save_success(
                self.connection,
                observed_at,
                [post],
                [candidate],
                method="api",
            )
        )
        save_failure(self.connection, observed_at, "失败", stage="llm", method="api")
        board = load_board(self.connection)

        self.assertEqual(board.method, "rules")
        self.assertIsNone(board.failed_at)
        self.assertTrue(run_succeeded(self.connection, observed_at))

        failure_time = observed_at + timedelta(hours=1)
        save_failure(self.connection, failure_time, "来源失败", stage="source")
        failed_board = load_board(self.connection)

        self.assertEqual(failed_board.failure_stage, "source")
        self.assertFalse(run_succeeded(self.connection, failure_time))
        self.assertEqual(
            self.connection.execute(
                "SELECT failure_stage, raw_count FROM runs WHERE observed_at = ?",
                ("2026-12-17T09:00:00.000000+00:00",),
            ).fetchone(),
            ("source", 0),
        )

        llm_failure_time = failure_time + timedelta(hours=1)
        save_failure(
            self.connection,
            llm_failure_time,
            "模型超时",
            stage="llm",
            method="api",
            raw_count=88,
        )
        self.assertEqual(
            self.connection.execute(
                "SELECT raw_count, method, failure_stage FROM runs WHERE observed_at = ?",
                ("2026-12-17T10:00:00.000000+00:00",),
            ).fetchone(),
            (88, "api", "llm"),
        )
        self.assertEqual(
            self.connection.execute("SELECT COUNT(*) FROM heat_snapshots").fetchone()[0],
            1,
        )

    def test_invalid_method_and_stage_do_not_write(self) -> None:
        """非法筛选方式或失败阶段应在写入前被拒绝。"""
        observed_at = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        post = _post("BV1AAA", "梗")
        candidate = Candidate(meme=Meme(key="meme-a", name="梗 A"), posts=(post,), confirmed=True)

        with self.assertRaises(ValueError):
            save_success(self.connection, observed_at, [post], [candidate], method="codex")
        with self.assertRaises(ValueError):
            save_failure(self.connection, observed_at, "错误", stage="unknown")
        with self.assertRaises(ValueError):
            save_failure(self.connection, observed_at, "错误", method="codex")
        with self.assertRaises(ValueError):
            save_failure(self.connection, observed_at, "错误", raw_count=-1)

        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_known_memes_returns_recent_unique_limit_eighty(self) -> None:
        """已知词条应按最近使用排序、去重，并最多返回 80 条。"""
        first_time = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        second_time = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        posts = [_post("BV1AAA", "梗 A"), _post("BV1BBB", "梗 B")]
        candidates = [
            Candidate(
                meme=Meme(key="meme-a", name="梗 A", explanation="解释 A"),
                posts=(posts[0],),
                confirmed=True,
            ),
            Candidate(
                meme=Meme(key="meme-b", name="梗 B"),
                posts=(posts[1],),
                confirmed=False,
            ),
        ]

        self.assertEqual(known_memes(self.connection), ())
        save_success(self.connection, first_time, posts, candidates)
        save_success(self.connection, second_time, [posts[1]], [candidates[1]])
        second = known_memes(self.connection)

        self.assertEqual(second[0], candidates[1].meme, "最近使用的词条应排在最前")
        self.assertEqual(second[0].explanation, "")
        self.assertIn(Meme(key="meme-a", name="梗 A", explanation="解释 A"), second)

        many_posts = [_post(f"BV{i:04d}", f"标题 {i}") for i in range(81)]
        many_candidates = [
            Candidate(
                meme=Meme(key=f"meme-{i}", name=f"梗 {i}", explanation=f"解释 {i}"),
                posts=(many_posts[i],),
                confirmed=True,
            )
            for i in range(81)
        ]
        save_success(
            self.connection,
            second_time + timedelta(hours=1),
            many_posts,
            many_candidates,
        )
        limited = known_memes(self.connection)

        self.assertEqual(len(limited), 80)
        self.assertEqual(len({meme.key for meme in limited}), 80)
        self.assertEqual([meme.key for meme in limited[:3]], ["meme-80", "meme-79", "meme-78"])
        self.assertNotIn("meme-0", {meme.key for meme in limited})

    def test_run_succeeded_tracks_same_observation_state(self) -> None:
        """同一观测在不同时区表示下应返回一致的记录状态。"""
        observed_at = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        beijing = observed_at.astimezone(timezone(timedelta(hours=8)))
        post = _post("BV1AAA", "梗")
        candidate = Candidate(meme=Meme(key="meme-a", name="梗 A"), posts=(post,), confirmed=True)

        self.assertIsNone(run_succeeded(self.connection, observed_at))
        save_failure(self.connection, observed_at, "HTTP 503")
        self.assertFalse(run_succeeded(self.connection, beijing))

        next_time = observed_at + timedelta(hours=1)
        self.assertIsNone(run_succeeded(self.connection, next_time))
        save_success(self.connection, next_time, [post], [candidate])
        self.assertTrue(run_succeeded(self.connection, next_time.astimezone(timezone(timedelta(hours=8)))))
        with self.assertRaises(ValueError):
            run_succeeded(self.connection, datetime(2026, 12, 17, 8, 0))


if __name__ == "__main__":
    unittest.main()
