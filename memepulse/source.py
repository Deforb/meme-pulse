"""B 站公开热门视频采集与解析。"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request

from .models import Post

_ENDPOINT: str = "https://api.bilibili.com/x/web-interface/popular"
_PAGE_SIZE: int = 20
_MAX_PAGE: int = 6
_PAGE_INTERVAL_SECONDS: float = 1.1
_TIMEOUT_SECONDS: int = 20
_BVID_PATTERN: re.Pattern[str] = re.compile(r"BV[0-9A-Za-z]{10}")


class SourceError(RuntimeError):
    """公开来源请求或响应解析失败。"""


def parse_page(payload: bytes) -> tuple[list[Post], bool]:
    """解析一页 B 站公开热门接口响应。

    Args:
        payload: 接口返回的原始 UTF-8 JSON 字节。

    Returns:
        当前页原帖列表及 ``no_more`` 标记。

    Raises:
        SourceError: UTF-8 解码、结构、字段或数值校验失败。
    """
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise SourceError("响应不是合法的 UTF-8") from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SourceError("响应不是合法的 JSON") from exc

    if not isinstance(data, dict):
        raise SourceError("响应顶层结构异常")

    code = data.get("code")
    if type(code) is not int or code != 0:
        message = data.get("message")
        raise SourceError(f"接口返回异常 code={code!r} message={message!r}")

    page = data.get("data")
    if not isinstance(page, dict):
        raise SourceError("响应缺少 data 对象")

    items = page.get("list")
    no_more = page.get("no_more")
    if not isinstance(items, list) or not isinstance(no_more, bool):
        raise SourceError("响应缺少 list 或 no_more 字段")

    # 空列表无法构成有效榜单页，直接视为来源异常。
    if not items:
        raise SourceError("响应列表为空")

    posts: list[Post] = []
    for index, item in enumerate(items):
        posts.append(_parse_item(item, index))
    return posts, no_more


def fetch_posts() -> list[Post]:
    """顺序抓取 B 站公开热门前 120 条候选原帖。

    最多抓取 6 页；接口明确返回 ``no_more`` 时提前结束。跨页去重由规则侧处理。

    Returns:
        按接口顺序拼接的全部原帖，不做跨页去重。

    Raises:
        SourceError: 任一页请求、解码或解析失败。
    """
    posts: list[Post] = []
    for page_number in range(1, _MAX_PAGE + 1):
        url = f"{_ENDPOINT}?ps={_PAGE_SIZE}&pn={page_number}"
        payload = _request_page(url)
        page_posts, no_more = parse_page(payload)
        posts.extend(page_posts)
        if no_more:
            return posts
        if page_number < _MAX_PAGE:
            time.sleep(_PAGE_INTERVAL_SECONDS)

    # 已按上限取满 6 页，共 120 条，直接返回。
    return posts


def _request_page(url: str) -> bytes:
    """请求单页公开接口并读取原始响应。

    Args:
        url: 完整公开接口地址。

    Returns:
        响应体原始字节。

    Raises:
        SourceError: 网络超时、HTTP 错误或请求异常。
    """
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "MemePulse/0.1 (public-source probe)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            status = response.status
            body = response.read()
    except urllib.error.HTTPError as exc:
        raise SourceError(f"HTTP 请求失败: {exc.code} {exc.reason}") from exc
    # URLError、TimeoutError 均继承 OSError；HTTPException 覆盖 IncompleteRead 等截断响应。
    except (OSError, http.client.HTTPException) as exc:
        raise SourceError(f"网络请求失败: {exc}") from exc
    if status != 200:
        raise SourceError(f"HTTP 状态异常: {status}")
    return body


def _parse_item(item: object, index: int) -> Post:
    """解析并校验列表中的单条视频数据。

    Args:
        item: 接口列表元素。
        index: 页内下标，仅用于错误定位。

    Returns:
        校验通过的原帖对象。

    Raises:
        SourceError: 条目结构、BV 号、标题或互动字段非法。
    """
    if not isinstance(item, dict):
        raise SourceError(f"第 {index} 条数据不是对象")

    bvid = item.get("bvid")
    if not isinstance(bvid, str) or not _BVID_PATTERN.fullmatch(bvid):
        raise SourceError(f"第 {index} 条 BV 号非法: {bvid!r}")

    title = item.get("title")
    if not isinstance(title, str) or not title.strip():
        raise SourceError(f"第 {index} 条标题缺失或非法")

    stat = item.get("stat")
    if not isinstance(stat, dict):
        raise SourceError(f"第 {index} 条缺少 stat 互动数据")

    views = _require_non_negative_int(stat.get("view"), index, "view")
    likes = _require_non_negative_int(stat.get("like"), index, "like")
    category = _optional_str(item.get("tname"))
    author_id = _optional_author_id(item.get("owner"))

    return Post(
        bvid=bvid,
        title=title,
        views=views,
        likes=likes,
        category=category,
        author_id=author_id,
    )


def _require_non_negative_int(value: object, index: int, field: str) -> int:
    """校验必填非负整数互动字段。

    Args:
        value: 原始字段值。
        index: 页内下标。
        field: 字段名。

    Returns:
        校验通过的整数值。

    Raises:
        SourceError: 字段缺失或不是非负整数。
    """
    # bool 是 int 子类，需显式排除并使用 type 严格校验。
    if type(value) is not int or value < 0:
        raise SourceError(f"第 {index} 条互动字段 {field} 非法: {value!r}")
    return value


def _optional_str(value: object) -> str:
    """将可选文本字段转为字符串，缺失时留空。

    Args:
        value: 原始字段值。

    Returns:
        文本或空字符串。
    """
    return value if isinstance(value, str) else ""


def _optional_author_id(owner: object) -> str:
    """提取可选作者 ID，缺失或类型异常时留空。

    Args:
        owner: owner 对象。

    Returns:
        作者 mid 字符串或空字符串。
    """
    if not isinstance(owner, dict):
        return ""
    mid = owner.get("mid")
    # mid 可能为整数或字符串，bool 不视为有效 ID。
    if isinstance(mid, bool) or not isinstance(mid, (int, str)):
        return ""
    return str(mid)
