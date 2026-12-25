"""SQLite 存储层：稳定原帖、梗词条、运行记录与热度快照。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .models import PLATFORM, Board, Candidate, Meme, Mention, Post

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS upload_cache (
        uid TEXT NOT NULL,
        bvid TEXT NOT NULL,
        position INTEGER,
        discoveries TEXT,
        language TEXT,
        PRIMARY KEY (uid, bvid)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS posts (
        bvid TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        category TEXT NOT NULL,
        author_id TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        explanation TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        succeeded INTEGER NOT NULL CHECK (succeeded IN (0, 1)),
        raw_count INTEGER NOT NULL CHECK (raw_count >= 0),
        source TEXT NOT NULL DEFAULT 'popular',
        source_note TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        method TEXT NOT NULL DEFAULT 'rules' CHECK (method IN ('rules', 'api')),
        failure_stage TEXT NOT NULL DEFAULT '' CHECK (failure_stage IN ('', 'source', 'llm')),
        UNIQUE (platform, observed_at)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mentions (
        run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        meme_id INTEGER NOT NULL REFERENCES memes(id),
        candidate_position INTEGER NOT NULL,
        bvid TEXT NOT NULL,
        title TEXT NOT NULL,
        owner TEXT NOT NULL,
        part INTEGER NOT NULL,
        second INTEGER NOT NULL,
        PRIMARY KEY (run_id, meme_id, bvid, part)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS heat_snapshots (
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

_VALID_METHODS = frozenset({"rules", "api"})
_VALID_FAILURE_STAGES = frozenset({"source", "llm"})
_KNOWN_MEME_LIMIT = 80


def _utc_text(value: datetime) -> str:
    """把带时区时间规范为定长 UTC ISO 字符串。

    Args:
        value: 带时区的 datetime。

    Returns:
        可进行字典序比较的 UTC ISO 字符串。

    Raises:
        ValueError: 时间缺少时区信息。
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("时间必须包含时区信息")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_utc(value: str) -> datetime:
    """把数据库中的 ISO 时间字符串还原为 UTC 时区 datetime。

    Args:
        value: 存储层写入的 ISO 时间字符串。

    Returns:
        带 UTC 时区的 datetime。
    """
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _validate_method(method: str) -> None:
    """校验筛选方式是否为受支持的取值。

    Args:
        method: 待校验的筛选方式。

    Raises:
        ValueError: 取值不在 rules 或 api 中。
    """
    if method not in _VALID_METHODS:
        raise ValueError(f"不支持的筛选方式: {method}")


def _validate_failure_stage(stage: str) -> None:
    """校验失败阶段是否为受支持的取值。

    Args:
        stage: 待校验的失败阶段。

    Raises:
        ValueError: 取值不在 source 或 llm 中。
    """
    if stage not in _VALID_FAILURE_STAGES:
        raise ValueError(f"不支持的失败阶段: {stage}")


def _migrate_runs(connection: sqlite3.Connection) -> None:
    """为旧库补充筛选方式与失败阶段列，并回填旧失败记录。

    Args:
        connection: 当前事务内的 SQLite 连接。
    """
    columns = {
        str(row[1])
        for row in connection.execute("PRAGMA table_info(runs)").fetchall()
    }
    if "source" not in columns:
        connection.execute("ALTER TABLE runs ADD COLUMN source TEXT NOT NULL DEFAULT 'popular'")
    if "source_note" not in columns:
        connection.execute("ALTER TABLE runs ADD COLUMN source_note TEXT NOT NULL DEFAULT ''")
    if "method" not in columns:
        connection.execute(
            "ALTER TABLE runs ADD COLUMN method TEXT NOT NULL DEFAULT 'rules' "
            "CHECK (method IN ('rules', 'api'))"
        )
    if "failure_stage" not in columns:
        connection.execute(
            "ALTER TABLE runs ADD COLUMN failure_stage TEXT NOT NULL DEFAULT '' "
            "CHECK (failure_stage IN ('', 'source', 'llm'))"
        )
        # 仅首次补齐列时回填旧失败记录，后续初始化与离线渲染不再写库
        connection.execute(
            "UPDATE runs SET failure_stage = 'source' WHERE succeeded = 0"
        )


def _save_post(
    connection: sqlite3.Connection,
    post: Post,
    *,
    update_metadata: bool,
) -> None:
    """按 BVID 写入稳定原帖，必要时更新其最新元数据。

    Args:
        connection: 当前事务内的 SQLite 连接。
        post: 待写入的原帖。
        update_metadata: 当前批次不早于最新成功批次时允许更新元数据。
    """
    values = (
        post.bvid,
        post.title,
        post.url,
        post.category,
        post.author_id,
    )
    if not update_metadata:
        connection.execute(
            """
            INSERT INTO posts (bvid, title, url, category, author_id)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(bvid) DO NOTHING
            """,
            values,
        )
        return
    connection.execute(
        """
        INSERT INTO posts (bvid, title, url, category, author_id)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(bvid) DO UPDATE SET
            title = excluded.title,
            url = excluded.url,
            category = excluded.category,
            author_id = excluded.author_id
        """,
        values,
    )


def _save_meme(
    connection: sqlite3.Connection,
    meme: Meme,
    *,
    update_metadata: bool,
) -> int:
    """按稳定 key 写入梗词条并返回数据库主键。

    Args:
        connection: 当前事务内的 SQLite 连接。
        meme: 待写入的梗词条。
        update_metadata: 当前批次不早于最新成功批次时允许更新名称与解释。

    Returns:
        梗词条对应的数据库主键。

    Raises:
        RuntimeError: 梗词条写入后无法读取。
    """
    values = (meme.key, meme.name, meme.explanation)
    if update_metadata:
        connection.execute(
            """
            INSERT INTO memes (key, name, explanation)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                name = excluded.name,
                explanation = excluded.explanation
            """,
            values,
        )
    else:
        connection.execute(
            """
            INSERT INTO memes (key, name, explanation)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO NOTHING
            """,
            values,
        )

    row = connection.execute("SELECT id FROM memes WHERE key = ?", (meme.key,)).fetchone()
    if row is None:
        raise RuntimeError(f"梗词条写入失败: {meme.key}")
    return int(row[0])


def initialize(connection: sqlite3.Connection) -> None:
    """初始化存储结构并安全迁移旧库，重复调用保持幂等。

    Args:
        connection: 已打开的 SQLite 连接。
    """
    connection.execute("PRAGMA foreign_keys = ON")
    with connection:
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)
        # 旧发现记录可能来自外语字幕，保留原数据，等待按指定语言重新分析。
        if "language" not in {row[1] for row in connection.execute("PRAGMA table_info(upload_cache)")}:
            connection.execute("ALTER TABLE upload_cache ADD COLUMN language TEXT")
        _migrate_runs(connection)


def save_success(
    connection: sqlite3.Connection,
    observed_at: datetime,
    posts: list[Post],
    candidates: list[Candidate],
    *,
    method: str = "rules",
    source: str = "popular",
    raw_count: int | None = None,
    source_note: str = "",
) -> bool:
    """保存一次成功采集的稳定原帖、候选榜单与热度快照。

    Args:
        connection: 已初始化的 SQLite 连接。
        observed_at: 带时区的观测时间。
        posts: 本次扫描到的全量原始帖子。
        candidates: 本次榜单候选，按页面展示顺序排列。
        method: 实际产出榜单的筛选方式，取值为 rules 或 api。
        source: 发现渠道，旧批次为 popular。
        source_note: 记录本轮使用的投稿范围和缺失情况。
        raw_count: 发现阶段的投稿数，缺省取原帖数量。

    Returns:
        是否为新的观测批次；同平台同观测时间重跑返回 False。

    Raises:
        ValueError: 筛选方式不受支持或观测时间缺少时区。
    """
    _validate_method(method)
    observed_text = _utc_text(observed_at)
    with connection:
        cursor = connection.execute(
            """
            INSERT INTO runs (
                platform, observed_at, succeeded, raw_count, error,
                method, failure_stage, source, source_note
            )
            VALUES (?, ?, 1, ?, '', ?, '', ?, ?)
            ON CONFLICT(platform, observed_at) DO NOTHING
            """,
            (PLATFORM, observed_text, len(posts) if raw_count is None else raw_count,
             method, source, source_note),
        )
        if cursor.rowcount == 0:
            return False

        run_id = cursor.lastrowid
        if run_id is None:
            raise RuntimeError("成功批次写入失败")

        latest = connection.execute(
            """
            SELECT observed_at
            FROM runs
            WHERE platform = ? AND succeeded = 1
            ORDER BY observed_at DESC, id DESC
            LIMIT 1
            """,
            (PLATFORM,),
        ).fetchone()
        # 只允许最新批次更新词条与原帖元数据，避免旧批次覆盖新数据
        update_metadata = latest is not None and str(latest[0]) == observed_text

        for post in posts:
            _save_post(connection, post, update_metadata=update_metadata)

        for candidate_position, candidate in enumerate(candidates):
            meme_id = _save_meme(
                connection,
                candidate.meme,
                update_metadata=update_metadata,
            )
            # 未找到独立佐证也保留发现位置，不为讲解视频写热度快照。
            for mention in candidate.mentions:
                connection.execute(
                    """
                    INSERT INTO mentions (
                        run_id, meme_id, candidate_position, bvid, title, owner, part, second
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, meme_id, candidate_position, mention.bvid, mention.title,
                     mention.owner, mention.part, mention.second),
                )
            for post_position, post in enumerate(candidate.posts):
                connection.execute(
                    """
                    INSERT INTO heat_snapshots (
                        run_id, meme_id, bvid, views, likes,
                        candidate_position, post_position, confirmed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        meme_id,
                        post.bvid,
                        post.views,
                        post.likes,
                        candidate_position,
                        post_position,
                        int(candidate.confirmed),
                    ),
                )

    return True


def save_failure(
    connection: sqlite3.Connection,
    observed_at: datetime,
    error: str,
    *,
    stage: str = "source",
    method: str = "rules",
    raw_count: int = 0,
    source: str = "popular",
) -> None:
    """记录一次采集或筛选失败，不写入热度快照。

    Args:
        connection: 已初始化的 SQLite 连接。
        observed_at: 带时区的观测时间。
        error: 可读的失败原因。
        stage: 失败阶段，取值为 source 或 llm。
        method: 本次请求使用的筛选方式，取值为 rules 或 api。
        raw_count: 失败前已拉取的原始条数；来源失败保持 0。
        source: 失败批次请求的发现渠道。

    Raises:
        ValueError: 失败阶段或筛选方式不受支持、原始条数为负数，
            或观测时间缺少时区。
    """
    _validate_failure_stage(stage)
    _validate_method(method)
    if raw_count < 0:
        raise ValueError("原始条数不能为负数")
    observed_text = _utc_text(observed_at)
    with connection:
        connection.execute(
            """
            INSERT INTO runs (
                platform, observed_at, succeeded, raw_count, error,
                method, failure_stage, source
            )
            VALUES (?, ?, 0, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, observed_at) DO NOTHING
            """,
            (PLATFORM, observed_text, raw_count, error, method, stage, source),
        )


def load_board(connection: sqlite3.Connection) -> Board:
    """读取最近一次成功榜单，并恢复筛选方式与最新失败状态。

    Args:
        connection: 已初始化的 SQLite 连接。

    Returns:
        最近一次成功榜单；无历史时观测时间为 None。
        method 为最近成功批次的筛选方式；仅当失败晚于最近成功
        或无成功记录时，failed_at 与 failure_stage 才非空。
    """
    latest_success = connection.execute(
        """
        SELECT id, observed_at, raw_count, method, source, source_note
        FROM runs
        WHERE platform = ? AND succeeded = 1
        ORDER BY observed_at DESC, id DESC
        LIMIT 1
        """,
        (PLATFORM,),
    ).fetchone()
    latest_failure = connection.execute(
        """
        SELECT observed_at, failure_stage
        FROM runs
        WHERE platform = ? AND succeeded = 0
        ORDER BY observed_at DESC, id DESC
        LIMIT 1
        """,
        (PLATFORM,),
    ).fetchone()
    success_text = None if latest_success is None else str(latest_success[1])

    failed_at = None
    failure_stage = ""
    if latest_failure is not None:
        failure_text = str(latest_failure[0])
        if success_text is None or failure_text > success_text:
            failed_at = _parse_utc(failure_text)
            failure_stage = str(latest_failure[1])
            if failure_stage not in _VALID_FAILURE_STAGES:
                failure_stage = "source"

    if latest_success is None:
        return Board(
            observed_at=None,
            candidates=(),
            raw_count=0,
            failed_at=failed_at,
            method="rules",
            failure_stage=failure_stage,
        )

    run_id = int(latest_success[0])
    observed_at = _parse_utc(str(latest_success[1]))
    method = str(latest_success[3])
    if method not in _VALID_METHODS:
        method = "rules"
    rows = connection.execute(
        """
        SELECT s.candidate_position, m.key, m.name, m.explanation, s.confirmed,
               p.bvid, p.title, s.views, s.likes, p.category, p.author_id
        FROM heat_snapshots AS s
        JOIN memes AS m ON m.id = s.meme_id
        JOIN posts AS p ON p.bvid = s.bvid
        WHERE s.run_id = ?
        ORDER BY s.candidate_position ASC, s.post_position ASC
        """,
        (run_id,),
    ).fetchall()

    # 用批次内的展示位置合并两类证据，避免多条讲解和用例联表后重复。
    entries: dict[int, tuple[Meme, bool]] = {}
    posts: dict[int, list[Post]] = {}
    mentions: dict[int, list[Mention]] = {}
    for row in connection.execute(
        """
        SELECT t.candidate_position, m.key, m.name, m.explanation,
               t.bvid, t.title, t.owner, t.part, t.second
        FROM mentions AS t JOIN memes AS m ON m.id = t.meme_id
        WHERE t.run_id = ? ORDER BY t.candidate_position, t.rowid
        """,
        (run_id,),
    ):
        position = row[0]
        entries[position] = (Meme(*row[1:4]), False)
        mentions.setdefault(position, []).append(Mention(*row[4:]))
    for row in rows:
        position = row[0]
        entries[position] = (Meme(*row[1:4]), bool(row[4]))
        posts.setdefault(position, []).append(Post(*row[5:]))

    candidates = tuple(
        Candidate(meme, tuple(posts.get(pos, ())), confirmed, tuple(mentions.get(pos, ())))
        for pos, (meme, confirmed) in sorted(entries.items())
    )
    return Board(
        observed_at=observed_at,
        candidates=candidates,
        raw_count=int(latest_success[2]),
        failed_at=failed_at,
        method=method,
        failure_stage=failure_stage,
        source=str(latest_success[4]),
        source_note=str(latest_success[5]),
    )


def known_memes(connection: sqlite3.Connection) -> tuple[Meme, ...]:
    """返回最近使用过的梗词条，去重并按最近使用倒序最多取 80 个。

    Args:
        connection: 已初始化的 SQLite 连接。

    Returns:
        跨批次稳定的梗词条元组，同一条目只出现一次。
    """
    rows = connection.execute(
        """
        SELECT m.key, m.name, m.explanation
        FROM memes AS m
        LEFT JOIN (
            SELECT meme_id, run_id FROM heat_snapshots
            UNION
            SELECT meme_id, run_id FROM mentions
        ) AS s ON s.meme_id = m.id
        LEFT JOIN runs AS r ON r.id = s.run_id
        GROUP BY m.id
        ORDER BY MAX(r.observed_at) DESC, m.id DESC
        LIMIT ?
        """,
        (_KNOWN_MEME_LIMIT,),
    ).fetchall()
    return tuple(
        Meme(key=str(row[0]), name=str(row[1]), explanation=str(row[2]))
        for row in rows
    )


def run_succeeded(
    connection: sqlite3.Connection,
    observed_at: datetime,
) -> bool | None:
    """查询同一平台同一观测时间已有记录的成功状态。

    Args:
        connection: 已初始化的 SQLite 连接。
        observed_at: 带时区的观测时间。

    Returns:
        无记录时为 None，已成功为 True，已失败为 False。

    Raises:
        ValueError: 观测时间缺少时区。
    """
    observed_text = _utc_text(observed_at)
    row = connection.execute(
        """
        SELECT succeeded
        FROM runs
        WHERE platform = ? AND observed_at = ?
        """,
        (PLATFORM, observed_text),
    ).fetchone()
    if row is None:
        return None
    return bool(row[0])
