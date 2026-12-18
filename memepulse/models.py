"""MemePulse 共享数据模型。"""

from dataclasses import dataclass
from datetime import datetime

PLATFORM = "bilibili"


@dataclass(frozen=True)
class Post:
    """B 站热门候选原帖。"""

    bvid: str
    title: str
    views: int
    likes: int
    category: str = ""
    author_id: str = ""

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
class Candidate:
    """一次榜单中的梗候选及其佐证原帖。"""

    meme: Meme
    posts: tuple[Post, ...]
    confirmed: bool


@dataclass(frozen=True)
class Board:
    """本地榜单页面渲染所需的数据。"""

    observed_at: datetime | None
    candidates: tuple[Candidate, ...]
    raw_count: int
    failed_at: datetime | None = None
    method: str = "rules"
    failure_stage: str = ""
