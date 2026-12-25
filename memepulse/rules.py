"""热门视频的梗识别、别名归并、确认分层与排序规则。"""

from __future__ import annotations

import re
import unicodedata

from .lexicon import (
    CHARACTER_ROLE_SUFFIXES,
    LEXICON,
    NOVEL_CONTEXT_MARKERS,
    NOVEL_PHRASE_BLOCKLIST,
    REJECT_TITLE_MARKERS,
    LexiconEntry,
)
from .models import Candidate, Meme, Post

_BREAKOUT_MIN_LIKES = 50_000
_MULTI_AUTHOR_MIN_AUTHORS = 2
_MULTI_AUTHOR_MIN_VIEWS = 30_000
_MULTI_AUTHOR_MIN_LIKES = 1_000
_MAX_NOVEL_PHRASE_LENGTH = 12

_QUOTED_PHRASE_PATTERN = re.compile(r'[「『“"]([^」』”"]{2,24})[」』”"]')
_AIRBORNE_PHRASE_PATTERN = re.compile(
    r"空耳(?:版)?[】\]\s：:丨|_\-—]*([\u4e00-\u9fff]{2,12})"
)


def compact_text(text: str) -> str:
    """将文本归一化为只含中文、字母和数字的紧凑形式。

    Args:
        text: 原始文本。

    Returns:
        去除空白、标点、表情符号并转为小写字母后的文本。
    """
    normalized = unicodedata.normalize("NFKC", text)
    return "".join(char for char in normalized if char.isalnum()).lower()


def _compact_all(items: tuple[str, ...]) -> tuple[str, ...]:
    """把词表逐项归一化为紧凑形式并过滤空项。

    Args:
        items: 原始词表。

    Returns:
        紧凑归一化后的词表。
    """
    return tuple(compact for item in items if (compact := compact_text(item)))


_COMPACT_ALIASES: tuple[tuple[str, LexiconEntry], ...] = tuple(
    (alias, entry)
    for entry in LEXICON
    for alias in _compact_all(entry.aliases)
)
_REJECT_TITLE_MARKERS = _compact_all(REJECT_TITLE_MARKERS)
_NOVEL_CONTEXT_MARKERS = _compact_all(NOVEL_CONTEXT_MARKERS)
_NOVEL_PHRASE_BLOCKLIST = _compact_all(NOVEL_PHRASE_BLOCKLIST)
_CHARACTER_ROLE_SUFFIXES = _compact_all(CHARACTER_ROLE_SUFFIXES)


def _contains_any(compact_text: str, markers: tuple[str, ...]) -> bool:
    """判断紧凑文本是否包含任一标记。

    Args:
        compact_text: 紧凑归一化后的文本。
        markers: 紧凑归一化后的标记词表。

    Returns:
        命中任一标记时返回 True。
    """
    return any(marker in compact_text for marker in markers)


def _match_lexicon(compact_title: str) -> LexiconEntry | None:
    """在明确词典中查找标题命中的词条。

    多个词条同时命中时取最长别名，保证一个视频只归属一个梗。

    Args:
        compact_title: 紧凑归一化后的标题。

    Returns:
        命中的词条；未命中时返回 None。
    """
    best_entry: LexiconEntry | None = None
    best_length = 0
    for alias, entry in _COMPACT_ALIASES:
        if len(alias) <= best_length or alias not in compact_title:
            continue
        best_entry = entry
        best_length = len(alias)
    return best_entry


def _clean_novel_phrase(raw_phrase: str) -> str | None:
    """校验并清洗引用语境中提取的新梗短语。

    Args:
        raw_phrase: 引号内或空耳标记后的原始短语。

    Returns:
        合法的紧凑短语；过短、过长、非中文、含书名号、沿用作品/剧集/
        角色形态或命中通用黑名单时返回 None。
    """
    if "《" in raw_phrase or "》" in raw_phrase:
        return None
    compact = compact_text(raw_phrase)
    if not 2 <= len(compact) <= _MAX_NOVEL_PHRASE_LENGTH:
        return None
    cjk_count = sum(1 for char in compact if "\u4e00" <= char <= "\u9fff")
    if cjk_count < 2 or cjk_count / len(compact) < 0.5:
        return None
    # 通用作品形态过滤：不靠作品名黑名单，靠“剧集/角色/作品”等语义。
    if _contains_any(compact, _NOVEL_PHRASE_BLOCKLIST):
        return None
    if any(compact.endswith(suffix) for suffix in _CHARACTER_ROLE_SUFFIXES):
        return None
    return compact


def _extract_novel_phrase(title: str, category: str) -> str | None:
    """从鬼畜、空耳或二创语境中保守提取带引用的待确认短语。

    只接受明确引号（或空耳标记后）的短中文短语，并排除书名号内的
    作品名及“剧集/角色”等通用作品形态，不维护具体作品黑名单。

    Args:
        title: 视频原始标题。
        category: 视频分区名。

    Returns:
        提取出的短词条；语境不足或命中过滤规则时返回 None。
    """
    context_compact = compact_text(f"{category}{title}")
    if not _contains_any(context_compact, _NOVEL_CONTEXT_MARKERS):
        return None

    has_airborne_context = compact_text("空耳") in context_compact
    raw_patterns: list[re.Pattern[str]] = [_QUOTED_PHRASE_PATTERN]
    if has_airborne_context:
        raw_patterns.append(_AIRBORNE_PHRASE_PATTERN)

    normalized_title = unicodedata.normalize("NFKC", title)
    # 先检查书名号：空耳语境里《作品名》是来源作品，不是梗本身。
    for pattern in raw_patterns:
        for match in pattern.finditer(normalized_title):
            phrase = _clean_novel_phrase(match.group(1))
            if phrase is not None:
                return phrase
    return None


def _identify_post(post: Post) -> tuple[LexiconEntry | None, str | None]:
    """识别单条帖子归属的明确词条或待确认新短语。

    Args:
        post: 待识别视频。

    Returns:
        二元组 ``(明确词条, 待确认短语)``；未命中时返回 ``(None, None)``。
    """
    compact_title = compact_text(post.title)
    if not compact_title or _contains_any(compact_title, _REJECT_TITLE_MARKERS):
        return None, None
    # 普通新闻、营销即使包含句式也先被拒绝；明确梗只在非新闻语境出现。

    # 地区/你们等主语 + “管这叫……”且句末带问号时，归并为同一种反问句式。
    if re.search(r"^[\u4e00-\u9fff]{1,6}管这叫.+[?？]+$", post.title.strip()):
        compact_title = compact_title.replace("管这叫", "你管这叫", 1)

    entry = _match_lexicon(compact_title)
    if entry is not None:
        return entry, None

    return None, _extract_novel_phrase(post.title, post.category)


def build_candidate(meme: Meme, posts: list[Post], *, confirmable: bool) -> Candidate:
    """按统一门槛构建候选，弱线索或不确定项始终留在待确认。

    Args:
        meme: 归一后的梗词条。
        posts: 同一梗下的原帖列表。
        confirmable: 是否已明确为可复用的梗，允许按热度确认。

    Returns:
        包含排序后原帖与确认状态的候选。
    """
    ranked_posts = sorted(
        posts,
        key=lambda post: (-post.likes, -post.views, post.bvid.strip()),
    )
    if not ranked_posts or not confirmable:
        return Candidate(meme=meme, posts=tuple(ranked_posts), confirmed=False)

    # 多人使用时，播放和点赞也必须由同一条代表视频提供。
    representative = ranked_posts[0]
    authors = {post.author_id.strip() for post in ranked_posts if post.author_id.strip()}
    confirmed = representative.likes >= _BREAKOUT_MIN_LIKES or (
        len(authors) >= _MULTI_AUTHOR_MIN_AUTHORS
        and representative.views >= _MULTI_AUTHOR_MIN_VIEWS
        and representative.likes >= _MULTI_AUTHOR_MIN_LIKES
    )
    return Candidate(meme=meme, posts=tuple(ranked_posts), confirmed=confirmed)


def sort_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """按确认分层、代表视频热度和稳定键排序候选。

    Args:
        candidates: 待排序的候选列表。

    Returns:
        排序后的新列表。
    """
    return sorted(
        candidates,
        key=lambda candidate: (
            not candidate.confirmed,
            -candidate.posts[0].likes if candidate.posts else 1,
            -candidate.posts[0].views if candidate.posts else 1,
            candidate.meme.key,
        ),
    )


def rank_posts(posts: list[Post]) -> list[Candidate]:
    """识别热门视频中的梗候选，并按确认状态与代表视频热度排序。

    Args:
        posts: 待筛选的热门视频列表；同一 BVID 只保留首次出现。

    Returns:
        梗候选列表，组内帖子按点赞降序，候选按确认优先、代表视频
        点赞降序、播放量降序及稳定键排序。
    """
    seen_bvids: set[str] = set()
    # 每个梗键对应 (明确词条或 None, 组内帖子)，新梗提取项没有明确词条。
    groups: dict[str, tuple[LexiconEntry | None, list[Post]]] = {}

    for post in posts:
        bvid = post.bvid.strip()
        if not bvid or bvid in seen_bvids:
            continue
        seen_bvids.add(bvid)

        entry, novel_phrase = _identify_post(post)
        if entry is not None:
            key = entry.key
        elif novel_phrase is not None:
            key = f"auto:{novel_phrase}"
        else:
            continue
        groups.setdefault(key, (entry, []))[1].append(post)

    candidates: list[Candidate] = []
    for key, (entry, posts_in_group) in groups.items():
        if entry is not None:
            meme = Meme(key=key, name=entry.name, explanation=entry.explanation)
            confirmable = True
        else:
            meme = Meme(key=key, name=key.removeprefix("auto:"), explanation="")
            confirmable = False
        candidates.append(
            build_candidate(meme, posts_in_group, confirmable=confirmable)
        )

    return sort_candidates(candidates)
