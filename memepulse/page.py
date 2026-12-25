"""渲染梗脉静态榜单页面。"""

from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from string import Template

from .models import Board, Candidate, Post

_BEIJING = timezone(timedelta(hours=8), "Asia/Shanghai")
_STALE_AFTER = timedelta(hours=6)
_TEMPLATE_PATH = Path(__file__).with_name("board.html")
_LIST_HEAD = (
    '<div class="list-head" aria-hidden="true">'
    "<span>序号</span><span>梗名与解释</span>"
    "<span>互动信号</span><span>B 站原帖</span>"
    "</div>"
)
_METHOD_LABELS: dict[str, str] = {
    "api": "模型筛选",
    "rules": "规则筛选",
}
_UPLOADER_NAMES: dict[str, str] = {
    "1544008396": "梗百科",
    "94510621": "梗指南",
}
_FILTER_EXPLANATIONS: dict[str, tuple[str, str]] = {
    "api": (
        "来源与模型判断",
        "来源是 B 站综合热门，每次最多取 120 条。整批标题和分区交给模型判断，"
        "完成别名归并；词典外的新梗也可以上榜。普通新闻、营销和仅进入热搜的事件"
        "不会被当作梗。",
    ),
    "rules": (
        "来源与词典筛选",
        "来源是 B 站综合热门，每次最多取 120 条，按标题匹配人工维护的热梗词典。"
        "普通新闻、营销和仅进入热搜的事件不上榜，同一梗的不同写法按词典别名合并为一条。",
    ),
    "": (
        "来源与筛选",
        "成功采集后，这里会显示本轮的发现来源和热度核实方式。",
    ),
}


def _require_aware(value: datetime, field: str) -> datetime:
    """确认时间带有有效时区。

    Args:
        value: 待检查的时间。
        field: 出错时显示的字段名。

    Returns:
        原时间对象。

    Raises:
        ValueError: 时间为 naive 时抛出。
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} 必须是带时区的 datetime")
    return value


def _beijing_text(value: datetime, field: str) -> str:
    """把时间格式化为北京时间文本。

    Args:
        value: 带时区的时间。
        field: 出错时显示的字段名。

    Returns:
        含年月日与时分的中文时间文本。
    """
    local = _require_aware(value, field).astimezone(_BEIJING)
    return (
        f"{local.year}年{local.month}月{local.day}日 "
        f"{local.hour:02d}:{local.minute:02d}"
    )


def _render_heat(post: Post | None) -> str:
    """渲染代表原帖的互动数字。

    Args:
        post: 代表原帖，缺失时为 None。

    Returns:
        以赞为主、播放为辅的转义 HTML。
    """
    if post is None:
        return '<span class="heat-empty">暂无互动数据</span>'
    # 只展示原帖上可核对的数字，不换算或推算热度。
    return (
        '<span class="heat-main"><span class="heat-label">赞</span>'
        f"<strong>{post.likes:,}</strong></span>"
        f'<span class="heat-sub"><span>播放 {post.views:,}</span></span>'
    )


def _render_mentions(candidate: Candidate) -> str:
    """渲染每个讲解出处的分 P 和首次命中时间，供读者复听。"""
    links: list[str] = []
    for mention in candidate.mentions:
        minutes, seconds = divmod(mention.second, 60)
        parts = [f"讲解 · {mention.owner}"]
        if mention.part != 1:
            parts.append(f"P{mention.part}")
        if mention.second:
            parts.append(f"{minutes:02d}:{seconds:02d}")
        label = " ".join(parts)
        links.append(
            f'<a class="mention" href="{escape(mention.url)}" title="{escape(mention.title)}" '
            f'target="_blank" rel="noopener noreferrer">{escape(label)} ↗</a>'
        )
    return "".join(links)


def _render_links(candidate: Candidate) -> str:
    """渲染代表原帖与其他原帖链接。

    Args:
        candidate: 候选词条。

    Returns:
        指向 B 站原帖的转义 HTML 链接组。
    """
    if not candidate.posts:
        if candidate.mentions:
            return '<span class="post-missing">暂未找到独立用例</span>'
        return '<span class="post-missing">暂无原帖</span>'
    if candidate.mentions:
        primary = candidate.posts[0]
        authors = len({post.author_id for post in candidate.posts if post.author_id})
        links_html = "".join(
            f'<a href="{escape(post.url)}" target="_blank" rel="noopener noreferrer">'
            f'{escape(post.title)} ↗</a>' for post in candidate.posts
        )
        return (
            f'<a class="post-link" href="{escape(primary.url)}" title="{escape(primary.title)}" '
            'target="_blank" rel="noopener noreferrer">代表视频 ↗</a>'
            f'<details class="evidence"><summary>{authors} 位作者 · {len(candidate.posts)} 条用例</summary>'
            f'{links_html}</details>'
        )
    name = escape(candidate.meme.name.strip())
    links: list[str] = []
    for index, post in enumerate(candidate.posts, start=1):
        label = "B 站原帖" if index == 1 else f"原帖 {index}"
        link_class = "post-link" if index == 1 else "post-link post-link-extra"
        links.append(
            f'<a class="{link_class}" href="{escape(post.url)}" '
            'target="_blank" rel="noopener noreferrer" '
            f'aria-label="打开{label}：{name}">'
            f'{label} <span class="arrow" aria-hidden="true">↗</span></a>'
        )
    return "".join(links)


def _render_entry(candidate: Candidate, index: int, pending: bool) -> str:
    """渲染榜单中的一条候选。

    Args:
        candidate: 候选词条。
        index: 在当前分区内从 1 开始的序号。
        pending: 是否属于待确认分区。

    Returns:
        单条榜单的转义 HTML。
    """
    if pending:
        rank_class, rank_label = "rank-pending", f"待确认第 {index} 条"
    elif index <= 3:
        rank_class, rank_label = f"rank-{index}", f"第 {index} 名"
    else:
        rank_class, rank_label = "rank-plain", f"第 {index} 名"

    primary = candidate.posts[0] if candidate.posts else None
    explanation = candidate.meme.explanation.strip()
    note_html = (
        f'<p class="meme-note">{escape(explanation)}</p>' if explanation else ""
    )
    top_class = f" is-top-{index}" if not pending and index <= 3 else ""
    return (
        f'<li class="entry{top_class}">'
        f'<div class="rank {rank_class}" aria-label="{rank_label}">'
        f'<span class="rank-num">{index:02d}</span></div>'
        f'<div class="meme"><h3 class="meme-name">'
        f"{escape(candidate.meme.name.strip())}</h3>{note_html}{_render_mentions(candidate)}</div>"
        f'<div class="heat">{_render_heat(primary)}</div>'
        f'<div class="sources">{_render_links(candidate)}</div>'
        "</li>"
    )


def _empty_state(title: str, description: str) -> str:
    """渲染简洁空态提示。

    Args:
        title: 空态标题。
        description: 一句补充说明。

    Returns:
        转义后的空态 HTML。
    """
    return (
        '<div class="empty-state">'
        f'<strong>{escape(title)}</strong>'
        f"<p>{escape(description)}</p>"
        "</div>"
    )


def _successful_method(board: Board) -> str:
    """返回最近一次成功榜单的筛选方式。

    Args:
        board: 当前榜单数据。

    Returns:
        api 或 rules；尚无成功榜单时返回空字符串，避免误标规则成功。
    """
    if board.observed_at is None:
        return ""
    return "api" if board.method == "api" else "rules"


def _failure_stage(board: Board) -> str:
    """返回最近一次失败所属阶段。

    Args:
        board: 当前榜单数据。

    Returns:
        llm、source；没有需要展示的失败时返回空字符串。
    """
    if board.failed_at is None:
        return ""
    return "llm" if board.failure_stage == "llm" else "source"


def render_page(board: Board, now: datetime | None = None) -> str:
    """渲染完整的梗脉静态榜单页面。

    Args:
        board: 要展示的榜单数据。
        now: 用于首次判断数据是否过期的带时区时间，默认取当前 UTC 时间。

    Returns:
        内联 CSS 与 JavaScript 的完整 HTML 文档。

    Raises:
        ValueError: 传入的 now 或榜单时间未带时区时抛出。
    """
    current = datetime.now(timezone.utc) if now is None else now
    current = _require_aware(current, "now")

    observed = None
    if board.observed_at is not None:
        observed = _require_aware(board.observed_at, "observed_at")
    stale = bool(observed and current - observed > _STALE_AFTER)
    # 未成功时 method 只是默认值，不能据此展示“规则筛选”或规则模式说明。
    method = _successful_method(board)
    failure_stage = _failure_stage(board)
    uploaders = board.source == "uploaders"

    if observed is None:
        status_text = "尚未成功判断" if failure_stage == "llm" else "尚未成功采集"
        status_main = (
            '<div class="status-main"><span class="status-kicker">采集状态</span>'
            f"<strong>{status_text}</strong></div>"
        )
        status_meta = ""
    else:
        method_badge = (
            f'<span class="method-badge" data-method="{method}">'
            f"{_METHOD_LABELS[method]}</span>"
        )
        status_main = (
            '<div class="status-main"><span class="status-kicker">最近一次成功采集</span>'
            f'<time datetime="{escape(observed.isoformat())}">'
            f"{_beijing_text(observed, 'observed_at')}</time>"
            '<span class="timezone">北京时间</span>'
            f"{method_badge}</div>"
        )
        stale_hidden = "" if stale else " hidden"
        count_label = "条讲解投稿" if uploaders else "条原始内容"
        count_text = board.source_note or f"本轮扫描 {board.raw_count:,} {count_label}"
        for uid, name in _UPLOADER_NAMES.items():
            count_text = count_text.replace(uid, name)
        status_meta = (
            '<div class="status-meta">'
            f'<span class="scan-count">{escape(count_text)}</span>'
            f'<span class="stale-badge" id="stale-badge" role="status"{stale_hidden}>'
            "数据已过期</span></div>"
        )

    failure_banner = ""
    if board.failed_at is not None:
        failed_at = _beijing_text(board.failed_at, "failed_at")
        failure_title = (
            "最近一次模型判断失败"
            if failure_stage == "llm"
            else "最近一次采集失败"
        )
        if observed is None:
            failure_detail = "暂时没有可显示的榜单。"
        else:
            failure_detail = "当前仍显示最近一次成功结果。"
        failure_banner = (
            '<div class="alert-failure" role="alert">'
            f"<span>{failure_title}（{failed_at}，北京时间）。"
            f"{failure_detail}</span></div>"
        )

    confirmed = [item for item in board.candidates if item.confirmed]
    pending = [item for item in board.candidates if not item.confirmed]
    if confirmed:
        confirmed_html = _LIST_HEAD + '<ol class="entries">' + "".join(
            _render_entry(item, index, pending=False)
            for index, item in enumerate(confirmed, start=1)
        ) + "</ol>"
    elif board.observed_at is None:
        if failure_stage == "llm":
            title = "模型暂未生成榜单"
            desc = "模型判断恢复后再运行一次采集，这里只显示带原帖的候选。"
        elif failure_stage == "source":
            title = "还没有成功采集的榜单"
            desc = "来源恢复后再运行一次采集，这里只显示带原帖的候选。"
        else:
            title = "榜单还是空的"
            desc = "运行一次采集后，这里只显示带原帖的候选。"
        confirmed_html = _empty_state(title, desc)
    elif pending:
        confirmed_html = _empty_state(
            "本轮暂无热梗上榜", "信号更弱的线索放在下方「待确认」。"
        )
    else:
        confirmed_html = _empty_state(
            "本轮暂无热梗上榜", "没有候选达到上榜条件，等下一轮采集再看。"
        )

    if pending:
        pending_html = _LIST_HEAD + '<ol class="entries">' + "".join(
            _render_entry(item, index, pending=True)
            for index, item in enumerate(pending, start=1)
        ) + "</ol>"
    elif board.observed_at is None:
        pending_desc = (
            "模型判断成功后，不确定或未达门槛的候选会列在这里。"
            if failure_stage == "llm"
            else "成功采集后，不确定或未达门槛的候选会列在这里。"
        )
        pending_html = _empty_state(
            "暂时没有待确认的线索",
            pending_desc,
        )
    else:
        pending_html = _empty_state(
            "本轮没有待确认的线索", "不确定或未达到上榜条件的候选会列在这里。"
        )

    rules_filter_title, rules_filter_copy = _FILTER_EXPLANATIONS[method]
    source_label = "来源：B 站综合热门"
    source_intro = "从 B 站综合热门里筛出梗和热词，每条都能点回原帖核对。"
    if observed is None:
        source_label = "来源：哔哩哔哩"
        source_intro = "查看梗的用法，点开视频核对热度。"
    elif uploaders:
        source_label = "来源：B 站讲梗视频"
        source_intro = "从 UP 主的讲解里找梗，看看近 30 天还有谁在用。"
        rules_filter_title = "讲解出处与独立用例"
        rules_filter_copy = (
            "从讲解视频的字幕或本地转写中定位梗。每个梗只查 B 站视频搜索首页，"
            "只统计近 30 天其他作者标题中出现的用例。讲解视频不计热度。"
        )
        if method == "api":
            rules_filter_copy += "模型根据标题和分区复核用法。"
    template = Template(_TEMPLATE_PATH.read_text(encoding="utf-8"))
    return template.substitute(
        source_label=source_label,
        source_intro=source_intro,
        observed_at_attr=escape(observed.isoformat()) if observed else "",
        stale_after_ms=str(int(_STALE_AFTER.total_seconds() * 1000)),
        status_main=status_main,
        status_meta=status_meta,
        failure_banner=failure_banner,
        rules_filter_title=rules_filter_title,
        rules_filter_copy=rules_filter_copy,
        confirmed_count=str(len(confirmed)),
        confirmed_content=confirmed_html,
        pending_count=str(len(pending)),
        pending_content=pending_html,
    )
