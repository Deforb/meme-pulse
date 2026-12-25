"""用独立作者近期发布的视频核实讲解中发现的梗。"""

from __future__ import annotations

import html
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta

import httpx
from bili_understanding import Settings

from . import judge, llm, rules
from .discovery import UPLOADERS, Discovery
from .models import Candidate, Post
from .search_terms import Terms
from .source import SourceError

WINDOW_DAYS = 30
_SEARCH = "https://api.bilibili.com/x/web-interface/search/type"
_EXPLAINER = re.compile(r"(什么梗|啥梗|梗百科|梗指南|梗科普|梗解说|梗的由来|梗的来源|广告|促销|教程|新闻)")
_HIGHLIGHT = re.compile(r'<em class="keyword">|</em>')


def parse_results(payload: object, now: datetime) -> list[Post]:
    """校验视频搜索首页，排除讲解者和观测窗口以外的视频。

    Args:
        payload: B 站视频搜索返回的 JSON。
        now: 本轮核验时间。

    Returns:
        带真实互动数字的近期视频，空搜索和接口异常分别处理。
    """
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise SourceError("搜索响应异常")
    data = payload.get("data")
    if payload["code"] or not isinstance(data, dict) or data.get("v_voucher") or payload.get("v_voucher"):
        raise SourceError(f"搜索失败或需要验证，code={payload['code']}")
    rows = data.get("result")
    if type(data.get("numResults")) is int and data["numResults"] == 0 and rows in (None, []):
        return []
    if not isinstance(rows, list) or not rows:
        raise SourceError("搜索结果缺少视频列表")

    posts: list[Post] = []
    earliest = (now - timedelta(days=WINDOW_DAYS)).timestamp()
    for row in rows:
        # 视频搜索会混排课堂卡片，不能把课程计作独立用例。
        if isinstance(row, dict) and row.get("type") == "ketang":
            continue
        if not isinstance(row, dict) or row.get("type") != "video":
            raise SourceError("搜索结果类型异常")
        if any(
            type(row.get(k)) is not int or not 0 <= row[k] < 2**63
            for k in ("play", "like", "pubdate", "mid")
        ):
            raise SourceError("搜索结果缺少有效的作者、发布时间或互动数据")
        bvid = row.get("bvid")
        if not isinstance(bvid, str) or not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
            raise SourceError("搜索结果 BV 号非法")
        if not row["mid"] or str(row["mid"]) in UPLOADERS:
            continue
        if not earliest <= row["pubdate"] <= now.timestamp():
            continue
        if not isinstance(row.get("title"), str) or not isinstance(row.get("typename", ""), str):
            raise SourceError("搜索结果标题或分区异常")
        title = html.unescape(_HIGHLIGHT.sub("", row["title"])).strip()
        category = row.get("typename", "")
        if not title or re.search(r"[\ud800-\udfff]", title + category):
            raise SourceError("搜索结果标题或分区无效")
        if judge.contains_forbidden(title) or judge.contains_forbidden(category):
            continue
        if _EXPLAINER.search(rules.compact_text(title)):
            continue
        posts.append(Post(bvid, title, row["play"], row["like"], category, str(row["mid"])))
    return posts


def _attach_login(request: httpx.Request, cookie: str) -> None:
    """在搜索接口已有的会话上补充登录信息，同名字段以本地配置为准。"""
    if not cookie:
        return
    # 让 httpx 先按域、路径和过期时间选择 Cookie，不能直接拼整个 Cookie 仓库。
    session = request.headers.get("Cookie", "")
    names = {part.partition("=")[0].strip() for part in cookie.split(";")}
    extra = [
        part.strip() for part in session.split(";")
        if part.strip() and part.partition("=")[0].strip() not in names
    ]
    request.headers["Cookie"] = "; ".join([cookie, *extra])


def search(
    discoveries: list[Discovery], now: datetime, plans: dict[str, Terms] | None = None,
) -> list[Post]:
    """先搜原名，再按模型建议补查，遇到访问限制立即终止。

    Args:
        discoveries: 本批已发现的梗。
        now: 统一的时间窗口终点。
        plans: API 模式下已校验的额外检索词。
    """
    if not discoveries:
        return []
    queries = {rules.compact_text(d.meme.name): d.meme.name for d in discoveries}
    for item in discoveries:
        if plans and item.meme.key in plans:
            plan = plans[item.meme.key]
            for term in plan.keywords:
                queries.setdefault(rules.compact_text(term), term)
            print(f"扩展「{item.meme.name}」搜索词 {plan.keywords}，标题变体 {plan.variants}", flush=True)
    posts: dict[str, Post] = {}
    headers = {"Referer": "https://search.bilibili.com/", "Accept": "application/json"}
    stage = "搜索页"
    try:
        cookie = Settings().bilibili_cookie
        with httpx.Client(timeout=20, headers={"User-Agent": "Mozilla/5.0 MemePulse/0.2"}) as client:
            # 建立公开搜索页会话，登录信息仅传给固定的站内 API。
            page = client.get(
                "https://search.bilibili.com/video", params={"keyword": discoveries[0].meme.name}
            )
            page.raise_for_status()
            for i, term in enumerate(queries.values(), 1):
                stage = f"搜索接口「{term}」"
                print(f"核实热度 [{i}/{len(queries)}] {term}", end=" ", flush=True)
                time.sleep(2)
                request = client.build_request(
                    "GET", _SEARCH, headers=headers,
                    params={"search_type": "video", "page": 1, "keyword": term},
                )
                _attach_login(request, cookie)
                response = client.send(request)
                response.raise_for_status()
                recent = parse_results(response.json(), now)
                print(f"近期初筛 {len(recent)} 条", flush=True)
                for post in recent:
                    posts.setdefault(post.bvid, post)
    except httpx.HTTPStatusError as exc:
        raise SourceError(f"{stage}请求失败 HTTP {exc.response.status_code}") from exc
    except (httpx.HTTPError, ValueError, OSError) as exc:
        raise SourceError(f"{stage}请求或响应解析失败") from exc
    return list(posts.values())


def _patterns(items: list[Discovery], plans: dict[str, Terms]) -> list[tuple[re.Pattern[str], str]]:
    """构建标题匹配规则，原词优先，其次按模板固定部分的长度降序。"""
    patterns = []
    for item in items:
        key = item.meme.key
        variants = plans[key].variants if key in plans else []
        for term in (*item.aliases, *variants):
            token = rules.compact_text(term)
            if not token:
                continue
            # 仅支持单个有界占位符，模型输出不能直接作为正则。
            parts = re.split("x{2,}", token, maxsplit=1) if key in plans else [token]
            size = sum(map(len, parts))
            if len(parts) > 1 and size < 2:
                continue
            pattern = re.compile(".{1,24}".join(re.escape(p) for p in parts))
            exact = term in item.aliases and len(parts) == 1
            patterns.append((exact, size, pattern, key))
    patterns.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [(pattern, key) for _, _, pattern, key in patterns]


def verify(
    discoveries: list[Discovery], posts: list[Post], method: str, plans: dict[str, Terms] | None = None,
) -> list[Candidate]:
    """本地匹配后按需审核语义，最终只用独立视频计算热度。

    Args:
        discoveries: 有讲解位置的候选。
        posts: 近期搜索结果，可能跨关键词重复。
        method: api 额外审核语义，rules 只做本地匹配。
        plans: 本轮额外标题变体，规则模式忽略。

    Returns:
        按统一阈值分层的榜单，未获佐证的词条保留在待确认。
    """
    excluded = {m.bvid for item in discoveries for m in item.mentions}
    matches: dict[str, list[Post]] = {item.meme.key: [] for item in discoveries}
    patterns = _patterns(discoveries, plans if method == "api" and plans else {})
    seen: set[str] = set()
    for post in posts:
        if post.bvid in seen or post.bvid in excluded or post.author_id in UPLOADERS:
            continue
        seen.add(post.bvid)
        title = rules.compact_text(post.title)
        for pattern, key in patterns:
            if pattern.search(title):
                matches[key].append(post)
                break

    approved = {}
    if method == "api":
        active = [d.meme for d in discoveries if matches[d.meme.key]]
        for start in range(0, len(active), 80):
            batch = tuple(active[start:start + 80])
            inputs = [p for m in batch for p in matches[m.key]]
            approved.update(judge.verify_usage(inputs, batch))

    candidates: list[Candidate] = []
    for item in discoveries:
        meme = item.meme
        evidence = matches[meme.key]
        clear = True
        if method == "api":
            meme, clear, selected = approved.get(meme.key, (meme, False, []))
            if any(p not in evidence for p in selected):
                raise llm.ModelError("模型将复用视频关联到了不匹配的梗")
            if plans:
                print(f"核验「{meme.name}」标题命中 {len(evidence)}，通过 {len(selected)}")
            evidence = selected
        candidate = rules.build_candidate(meme, evidence, confirmable=clear)
        candidates.append(replace(candidate, mentions=item.mentions))
    return rules.sort_candidates(candidates)
