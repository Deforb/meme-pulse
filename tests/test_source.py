"""B 站公开来源适配器离线固定样例测试。"""

from __future__ import annotations

import http.client
import json
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

from memepulse.models import Post
from memepulse.source import SourceError, fetch_posts, parse_page


def _payload(
    items: list[object],
    *,
    code: object = 0,
    no_more: object = False,
) -> bytes:
    """构造固定接口响应。

    Args:
        items: data.list 列表。
        code: 接口 code。
        no_more: 是否没有下一页。

    Returns:
        UTF-8 编码的 JSON 字节。
    """
    return json.dumps(
        {"code": code, "message": "OK", "data": {"list": items, "no_more": no_more}},
        ensure_ascii=False,
    ).encode("utf-8")


def _item(
    bvid: str,
    title: str,
    *,
    view: object = 1000,
    like: object = 100,
    tname: object = "搞笑",
    mid: object = 123,
) -> dict[str, object]:
    """构造固定接口条目。

    Args:
        bvid: BV 号。
        title: 视频标题。
        view: 播放量。
        like: 点赞量。
        tname: 分区名。
        mid: 作者 mid。

    Returns:
        接口列表条目字典。
    """
    return {
        "bvid": bvid,
        "title": title,
        "stat": {"view": view, "like": like},
        "tname": tname,
        "owner": {"mid": mid},
    }


def _response(body: bytes = b"", *, read_error: Exception | None = None) -> MagicMock:
    """构造模拟 urlopen 的上下文响应。

    Args:
        body: 正常读取时返回的字节。
        read_error: 读取时抛出的异常。

    Returns:
        配置好的响应对象。
    """
    response = MagicMock()
    response.status = 200
    response.read.return_value = body
    if read_error is not None:
        response.read.side_effect = read_error
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    return response


class ParsePageTestCase(unittest.TestCase):
    """验证成功解析与无效响应拒绝。"""

    def test_parse_page_success(self) -> None:
        """合法响应应返回完整字段与 no_more 标记。"""
        payload = _payload(
            [_item("BV1R9mSzKET1", "梗一", view=150, like=20, tname="搞笑", mid=999)],
            no_more=True,
        )

        posts, no_more = parse_page(payload)

        self.assertTrue(no_more)
        self.assertEqual(
            posts,
            [
                Post(
                    bvid="BV1R9mSzKET1",
                    title="梗一",
                    views=150,
                    likes=20,
                    category="搞笑",
                    author_id="999",
                )
            ],
        )

    def test_parse_page_keeps_optional_fields_empty(self) -> None:
        """缺少可选字段时应留空，不伪造数据。"""
        item = _item("BV1R9mSzKET1", "梗一")
        del item["tname"]
        del item["owner"]

        posts, _ = parse_page(_payload([item]))

        self.assertEqual(posts[0].category, "")
        self.assertEqual(posts[0].author_id, "")

    def test_parse_page_rejects_invalid_payloads(self) -> None:
        """空数据、坏编码、坏 BV 号、缺失互动和 API 错误都应抛出 SourceError。"""
        invalid_payloads = [
            b"\xff\xfe",
            b"not-json",
            _payload([], no_more=True),
            _payload([], no_more=False),
            _payload([_item("bad-bvid", "梗一")]),
            _payload([_item("BV1R9mSzKET1", "梗一", view=None)]),
            _payload([_item("BV1R9mSzKET1", "梗一", like=True)]),
            _payload([], code=-400),
            _payload([_item("BV1R9mSzKET1", "梗一")], code=False),
        ]

        for payload in invalid_payloads:
            with self.subTest(payload=payload[:60]):
                with self.assertRaises(SourceError):
                    parse_page(payload)


class FetchPostsTestCase(unittest.TestCase):
    """验证跨页顺序、提前结束与中途失败。"""

    def test_fetch_posts_respects_no_more_and_order(self) -> None:
        """出现 no_more 应提前停止并保留跨页顺序。"""
        pages = [
            _payload([_item("BV1AAAAAAAAA", "第一页")], no_more=False),
            _payload([_item("BV1BBBBBBBBB", "第二页")], no_more=True),
            _payload([_item("BV1CCCCCCCCC", "不应请求")], no_more=True),
        ]
        urls: list[str] = []

        def fake_request(url: str) -> bytes:
            """记录请求并返回对应页。"""
            urls.append(url)
            return pages[len(urls) - 1]

        with (
            patch("memepulse.source._request_page", side_effect=fake_request),
            patch("memepulse.source.time.sleep") as sleep,
        ):
            posts = fetch_posts()

        self.assertEqual([post.bvid for post in posts], ["BV1AAAAAAAAA", "BV1BBBBBBBBB"])
        self.assertEqual([url.split("pn=")[-1] for url in urls], ["1", "2"])
        self.assertEqual(sleep.call_count, 1)
        self.assertGreaterEqual(sleep.call_args.args[0], 1.0)

    def test_fetch_posts_stops_on_mid_batch_failure(self) -> None:
        """前页成功但后续 HTTP 失败时应抛错，且请求与实测探测一致。"""
        first_payload = _payload([_item("BV1AAAAAAAAA", "第一页")], no_more=False)
        requests: list[urllib.request.Request] = []
        timeouts: list[int] = []

        def fake_urlopen(request: urllib.request.Request, *, timeout: int) -> MagicMock:
            """首次返回成功页，第二次抛出 HTTP 错误。"""
            requests.append(request)
            timeouts.append(timeout)
            if len(requests) == 1:
                return _response(first_payload)
            raise urllib.error.HTTPError(
                request.full_url, 429, "Too Many Requests", {}, None
            )

        with (
            patch("memepulse.source.urllib.request.urlopen", side_effect=fake_urlopen),
            patch("memepulse.source.time.sleep") as sleep,
        ):
            with self.assertRaises(SourceError):
                fetch_posts()

        self.assertEqual(
            [request.full_url for request in requests],
            [
                "https://api.bilibili.com/x/web-interface/popular?ps=20&pn=1",
                "https://api.bilibili.com/x/web-interface/popular?ps=20&pn=2",
            ],
        )
        headers = {key.lower(): value for key, value in requests[0].header_items()}
        self.assertEqual(headers["user-agent"], "MemePulse/0.1 (public-source probe)")
        self.assertEqual(headers["accept"], "application/json")
        self.assertEqual(timeouts, [20, 20])
        self.assertEqual(sleep.call_count, 1)

    def test_fetch_posts_wraps_incomplete_read(self) -> None:
        """后续页读取截断（IncompleteRead）时应抛出 SourceError。"""
        first_payload = _payload([_item("BV1AAAAAAAAA", "第一页")], no_more=False)
        responses = [
            _response(first_payload),
            _response(read_error=http.client.IncompleteRead(b"partial", 100)),
        ]

        with (
            patch("memepulse.source.urllib.request.urlopen", side_effect=responses) as urlopen,
            patch("memepulse.source.time.sleep"),
        ):
            with self.assertRaises(SourceError) as caught:
                fetch_posts()

        self.assertIsInstance(caught.exception.__cause__, http.client.IncompleteRead)
        self.assertEqual(urlopen.call_count, 2)

    def test_fetch_posts_rejects_empty_first_page(self) -> None:
        """首屏空列表且 no_more=True 时应失败，避免清空已有榜单。"""
        payload = _payload([], no_more=True)

        with (
            patch("memepulse.source._request_page", return_value=payload) as request,
            patch("memepulse.source.time.sleep") as sleep,
        ):
            with self.assertRaises(SourceError):
                fetch_posts()

        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_fetch_posts_caps_at_six_pages(self) -> None:
        """未返回 no_more 时应抓满 6 页并返回全部 6 页条目。"""
        payload = _payload([_item("BV1AAAAAAAAA", "未结束")], no_more=False)

        with (
            patch("memepulse.source._request_page", return_value=payload) as request,
            patch("memepulse.source.time.sleep") as sleep,
        ):
            posts = fetch_posts()

        self.assertEqual(request.call_count, 6)
        self.assertEqual(sleep.call_count, 5)
        self.assertEqual(len(posts), 6)
        self.assertEqual([post.bvid for post in posts], ["BV1AAAAAAAAA"] * 6)
