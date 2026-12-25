"""MemePulse 共享数据模型。"""

from dataclasses import dataclass, field
from datetime import datetime

PLATFORM = "bilibili"


@dataclass(frozen=True)
class Post:
    """B 站视频及本次采集时的互动数据。"""

    bvid: str
    title: str
    views: int
    likes: int
    category: str = ""
    author_id: str = ""
    # 只供本轮投稿热度核验使用，不写入历史快照。
    description: str = field(default="", compare=False)
    search_keys: tuple[str, ...] = field(default=(), compare=False)

    @property
    def url(self) -> str:
        """返回可点击回原帖的固定链接。

        Returns:
            B 站视频页面地址。
        """
        return f"https://www.bilibili.com/video/{self.bvid}/"


@dataclass(frozen=True)
class Meme:
    """合并别名后的梗词条。"""

    key: str
    name: str
    explanation: str = ""


@dataclass(frozen=True)
class Mention:
    """讲解视频中提到梗的位置，独立于热度证据。"""

    bvid: str
    title: str
    owner: str
    part: int
    second: int

    @property
    def url(self) -> str:
        """返回直接跳到对应分 P 和秒数的视频地址。"""
        return f"https://www.bilibili.com/video/{self.bvid}/?p={self.part}&t={self.second}"


@dataclass(frozen=True)
class Candidate:
    """一次榜单中的梗候选及其佐证原帖。"""

    meme: Meme
    posts: tuple[Post, ...]
    confirmed: bool
    mentions: tuple[Mention, ...] = ()


@dataclass(frozen=True)
class Board:
    """本地榜单页面渲染所需的数据。"""

    observed_at: datetime | None
    candidates: tuple[Candidate, ...]
    raw_count: int
    failed_at: datetime | None = None
    method: str = "rules"
    failure_stage: str = ""
    source: str = "popular"
    source_note: str = ""
