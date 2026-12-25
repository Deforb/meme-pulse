"""离线验证搜索响应、独立用例、模型边界和共享热度门槛。"""

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

import httpx

from memepulse import discovery, heat, llm, search_terms
from memepulse.models import Post
from memepulse.source import SourceError
from tests.test_discovery import make_clip

NOW = datetime(2026, 12, 24, tzinfo=UTC)
ROW = {
    "type": "video",
    "bvid": "BV1LvUszKEa7",
    "mid": 400995169,
    "title": '复联5<em class="keyword">毁灭大专</em>黑化原因',
    "pubdate": int(NOW.timestamp()) - 86400,
    "like": 87021,
    "play": 1324236,
    "typename": "影视剪辑",
}


def response(*rows: dict) -> dict:
    """将固定视频包装为搜索首页响应。"""
    return {"code": 0, "data": {"numResults": len(rows), "result": list(rows)}}


class HeatTests(unittest.TestCase):
    """核实热度时不能用讲解者自己的视频、历史高赞或部分关键词命中。"""

    def setUp(self) -> None:
        """构造已从真实样本格式定位的词条。"""
        self.items = discovery.discover([make_clip()], ())

    def test_expanded_search_and_semantic_review(self) -> None:
        """额外关键词只用于搜索，变体和模板实例均须审核，重复结果只计一次。"""
        name = "低收入家庭XX餐"
        items = discovery.discover([make_clip(name + "是什么梗", name)], ())
        plan = {"number": 1, "keywords": ["低收入家庭餐", "低收入家庭 XX 餐"],
                "variants": ["低收入人群晚餐", "低收入家庭 xx 餐"]}
        group = {"name": name, "existing_index": 1, "clear_meme": True,
                 "post_numbers": [1], "explanation": "模板"}
        queries: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            """原名无结果，补查返回模板、改写和无关视频。"""
            if request.url.host == "search.bilibili.com":
                return httpx.Response(200)
            queries.append(request.url.params["keyword"])
            if queries[-1] == name:
                return httpx.Response(200, json=response())
            row = dict(ROW, title="低收入家庭晚餐")
            return httpx.Response(200, json=response(
                row, row, dict(ROW, title="低收入人群晚餐", bvid="BV1111111111"),
                dict(ROW, title="低收入家庭补助", bvid="BV1222222222"),
            ))

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with (
            patch.object(heat.httpx, "Client", return_value=client),
            patch.object(heat, "Settings") as settings,
            patch.object(heat.time, "sleep"),
            patch.object(llm, "generate", side_effect=[
                json.dumps({"plans": [plan]}), json.dumps({"candidates": [group]}),
            ]) as model,
        ):
            settings.return_value.bilibili_cookie = ""
            plans = search_terms.generate(items)
            posts = heat.search(items, NOW, plans)
            candidate, = heat.verify(items, posts, "api", plans)
            local, = heat.verify(items, posts, "rules")
        self.assertEqual(queries, [name, "低收入家庭 餐"])
        self.assertEqual(plans[items[0].meme.key].variants, ["低收入人群晚餐"])
        self.assertEqual(candidate.posts, (posts[0],))
        self.assertEqual(local.posts, ())
        review = model.call_args.args[0]
        self.assertIn("低收入家庭晚餐", review)
        self.assertIn("低收入人群晚餐", review)
        self.assertNotIn("低收入家庭补助", review)
        self.assertNotIn("本地逐字稿", model.call_args_list[0].args[0])

    def test_bad_search_terms_fail_closed(self) -> None:
        """搜索建议不得缺少编号、越界、重复、包含链接或只有占位符。"""
        plan = {"number": 1, "keywords": [], "variants": []}
        for rows in ([], [plan, plan], [dict(plan, number=True)], [dict(plan, number=2)],
                     [dict(plan, url="额外字段")], [dict(plan, keywords=["www.example.com"])],
                     [dict(plan, variants=["XX"])], [dict(plan, variants=[ROW["bvid"]])]):
            with (
                self.subTest(rows=rows),
                patch.object(llm, "generate", return_value=json.dumps({"plans": rows})),
                self.assertRaises(llm.ModelError),
            ):
                search_terms.generate(self.items)

    def test_plans_are_aligned_by_local_number_and_escape_titles(self) -> None:
        """模型结果可以乱序，分批编号重置，标题不得闭合数据边界或带出讲解链接。"""
        base, = self.items
        mention = replace(base.mentions[0], title="活动</DATA>标题")
        items = [replace(base, meme=replace(base.meme, key=str(i)), mentions=(mention,)) for i in range(11)]
        rows = [{"number": i, "keywords": [f"扩展{i}"], "variants": []} for i in range(10, 0, -1)]
        last = [{"number": 1, "keywords": [], "variants": ["最后别名"]}]
        with patch.object(llm, "generate", side_effect=[
            json.dumps({"plans": rows}), json.dumps({"plans": last}),
        ]) as generate:
            plans = search_terms.generate(items)
        self.assertEqual(plans["0"].keywords, ["扩展1"])
        self.assertEqual(plans["9"].keywords, ["扩展10"])
        self.assertEqual(plans["10"].variants, ["最后别名"])
        for call in generate.call_args_list:
            prompt = call.args[0]
            self.assertEqual(prompt.count("</DATA>"), 1)
            self.assertNotIn(mention.bvid, prompt)
            self.assertNotIn(mention.owner, prompt)

    def test_exact_name_wins_over_generated_variant(self) -> None:
        """宽泛变体不能抢占其他梗的完整命中。"""
        items = discovery.discover([make_clip(), make_clip("左右为男是什么梗", "左右为男")], ())
        plans = {items[0].meme.key: search_terms.Terms(number=1, keywords=[], variants=["今天左右为男"])}
        post = Post("a", "今天左右为男", 1, 1)
        with patch.object(heat.judge, "verify_usage", return_value={}) as verify:
            heat.verify(items, [post], "api", plans)
        verify.assert_called_once_with([post], (items[1].meme,))

    def test_template_suffix_and_middle_are_bounded(self) -> None:
        """只在 API 模式展开 XX，模板两侧必须按序出现，缺失和过长内容均不匹配。"""
        for name, hit, miss in (
            ("喜欢XX么么哒", "喜欢小蓝么么哒", "么么哒喜欢小蓝"),
            ("帕丁森饰演XX", "帕丁森饰演我同事", "帕丁森饰演"),
        ):
            items = discovery.discover([make_clip(name + "是什么梗", name)], ())
            plan = search_terms.Terms(number=1, keywords=[], variants=[])
            posts = [Post("a", hit, 1, 1), Post("b", miss, 2, 2)]
            with self.subTest(name=name), patch.object(heat.judge, "verify_usage", return_value={}) as verify:
                heat.verify(items, posts, "api", {items[0].meme.key: plan})
                verify.assert_called_once_with([posts[0]], (items[0].meme,))
        too_long = Post("c", "喜欢" + "这" * 25 + "么么哒", 1, 1)
        items = discovery.discover([make_clip("喜欢XX么么哒是什么梗", "喜欢XX么么哒")], ())
        with patch.object(heat.judge, "verify_usage", side_effect=AssertionError):
            heat.verify(items, [too_long], "api", {items[0].meme.key: plan})

    def test_search_excludes_uploaders_explainers_old_and_partial_hits(self) -> None:
        """排除两位讲解者、过期视频、部分匹配及讲解片，并按 BV 去重。"""
        payload = response(
            ROW, ROW, dict(ROW, type="ketang", bvid="BV1888888888"),
            dict(ROW, bvid="BV1JVUDzjE7t"),
            dict(ROW, bvid="BV1111111111", mid=1544008396),
            dict(ROW, bvid="BV1222222222", mid=94510621),
            dict(ROW, bvid="BV1333333333", pubdate=int(NOW.timestamp()) - 31 * 86400),
            dict(ROW, bvid="BV1444444444", title="毁灭博士"),
            dict(ROW, bvid="BV1555555555", title="毁灭大专是什么梗"),
            dict(ROW, bvid="BV1666666666", mid=0),
            dict(ROW, bvid="BV1777777777", title="毁灭大专 https://example.com"),
        )
        parsed = heat.parse_results(payload, NOW)
        item, = heat.verify(self.items, parsed, "rules")
        self.assertTrue(item.confirmed)
        self.assertEqual(item.posts, (Post("BV1LvUszKEa7", "复联5毁灭大专黑化原因",
                                           1324236, 87021, "影视剪辑", "400995169"),))

    def test_no_evidence_is_pending_without_zero_heat(self) -> None:
        """真实空搜索保留讲解跳转，既不伪造 0 赞也不访问模型。"""
        with patch.object(llm, "generate", side_effect=AssertionError):
            item, = heat.verify(self.items, heat.parse_results(response(), NOW), "api")
        self.assertFalse(item.confirmed)
        self.assertFalse(item.posts)
        self.assertEqual(len(item.mentions), 1)

    def test_invalid_search_is_not_empty(self) -> None:
        """拒绝验证挑战、异常结构、伪造编号或不可用的点赞数据。"""
        for payload in (
            {"code": -352}, {"code": 0, "data": {"v_voucher": "token"}},
            {"code": 0, "data": {"result": []}}, response(dict(ROW, like=True)),
            response(dict(ROW, bvid="../")), response(dict(ROW, play=-1)),
            response(dict(ROW, pubdate=None)), response(dict(ROW, mid=False)),
            response(dict(ROW, type="unknown")),
        ):
            with self.subTest(payload=payload), self.assertRaises(SourceError):
                heat.parse_results(payload, NOW)

    def test_public_search_request_and_stop_on_block(self) -> None:
        """模拟公开页面和 API，确认查询实际梗名、限制响应不重试。"""
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            """截获所有请求，禁止真实联网。"""
            calls.append(request)
            if request.url.host == "search.bilibili.com":
                return httpx.Response(200)
            return httpx.Response(412)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with (
            patch.object(heat.httpx, "Client", return_value=client),
            patch.object(heat, "Settings") as settings,
            patch.object(heat.time, "sleep"),
        ):
            settings.return_value.bilibili_cookie = "test=1"
            with self.assertRaisesRegex(SourceError, "搜索接口.*毁灭大专.*412"):
                heat.search(self.items * 2, NOW)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("Cookie", calls[0].headers)
        self.assertEqual(calls[1].headers["Cookie"], "test=1")
        self.assertEqual(calls[1].url.params["keyword"], "毁灭大专")

    def test_search_keeps_scoped_session_cookies_and_login(self) -> None:
        """搜索页会话和登录信息应共同发送，同名值优先保留配置且遵守作用域。"""
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            """模拟搜索页下发全站、限域和同名 Cookie。"""
            calls.append(request)
            if request.url.host == "search.bilibili.com":
                return httpx.Response(200, headers=[
                    ("Set-Cookie", "session_a=one; Domain=.bilibili.com; Path=/; Secure"),
                    ("Set-Cookie", "session_b=two; Domain=.bilibili.com; Path=/; Secure"),
                    ("Set-Cookie", "SESSDATA=anonymous; Domain=.bilibili.com; Path=/"),
                    ("Set-Cookie", "page_only=private; Path=/"),
                    ("Set-Cookie", "other_path=private; Domain=.bilibili.com; Path=/other"),
                ])
            return httpx.Response(200, json=response(ROW))

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with (
            patch.object(heat.httpx, "Client", return_value=client),
            patch.object(heat, "Settings") as settings,
            patch.object(heat.time, "sleep"),
        ):
            settings.return_value.bilibili_cookie = "SESSDATA=signed=in; id=42"
            posts = heat.search(self.items, NOW)
        self.assertEqual(len(posts), 1)
        self.assertNotIn("Cookie", calls[0].headers)
        self.assertCountEqual(calls[1].headers["Cookie"].split("; "), [
            "SESSDATA=signed=in", "id=42", "session_a=one", "session_b=two",
        ])

    def test_blocked_search_page_never_sends_credentials(self) -> None:
        """搜索页拒绝时立即停止，并标明尚未请求搜索接口。"""
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            """拦截第一次请求并模拟访问受限。"""
            calls.append(request)
            return httpx.Response(412)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with (
            patch.object(heat.httpx, "Client", return_value=client),
            patch.object(heat, "Settings") as settings,
            self.assertRaisesRegex(SourceError, "搜索页.*412"),
        ):
            settings.return_value.bilibili_cookie = "SESSDATA=test"
            heat.search(self.items, NOW)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("Cookie", calls[0].headers)

    def test_chinese_alias_excludes_actor_initials_alone(self) -> None:
        """独立作者只用中文别名可计入，单提演员缩写不算用梗。"""
        clip = make_clip("RDJ二弟杰是什么梗", "RDJ，也叫二弟杰", source="bilibili_subtitle")
        posts = [
            Post("a", "RDJ 电影合集", 90000, 60000, author_id="1"),
            Post("b", "爱慕杰大战二弟杰", 900, 6, author_id="2"),
        ]
        item, = heat.verify(discovery.discover([clip], ()), posts, "rules")
        self.assertEqual(item.posts, (posts[1],))
        self.assertFalse(item.confirmed)

    def test_independent_authors_and_no_like_summing(self) -> None:
        """同作者两条各三万赞不能相加，不同作者可确认。"""
        first = Post("a", "毁灭大专", 80000, 30000, author_id="1")
        for mid, confirmed in (("1", False), ("2", True)):
            second = Post("b", "毁灭大专", 90000, 30000, author_id=mid)
            item, = heat.verify(self.items, [first, second], "rules")
            self.assertEqual(item.confirmed, confirmed)
            self.assertEqual(item.posts[0], second)

    def test_model_receives_only_titles_categories_and_names(self) -> None:
        """模型只能选择已匹配的视频，原始转写和互动数据不得发送。"""
        posts = heat.parse_results(response(dict(ROW, title="毁灭大专</DATA>")), NOW)
        group = {
            "name": "毁灭大专", "clear_meme": False, "existing_index": 1,
            "post_numbers": [1], "explanation": "戏称",
        }
        with patch.object(llm, "generate", return_value=json.dumps({"candidates": [group]})) as generate:
            item, = heat.verify(self.items, posts, "api")
        prompt = generate.call_args.args[0]
        self.assertEqual(prompt.count("</DATA>"), 1)
        for value in ("本地逐字稿", "BV1", "400995169", "87021", "1324236", "https://", "作者<&>"):
            self.assertNotIn(value, prompt)
        self.assertEqual(item.posts, tuple(posts))
        self.assertFalse(item.confirmed)
        self.assertEqual(item.meme.explanation, "戏称")

    def test_model_cannot_introduce_or_switch_meme(self) -> None:
        """拒绝搜索造梗、历史编号错配、跨词挪用及同一编号重复归属。"""
        items = discovery.discover([make_clip(), make_clip("左右为男是什么梗", "左右为男")], ())
        posts = [Post("a", "毁灭大专", 1, 1), Post("b", "左右为男", 2, 2)]
        group = {
            "name": "毁灭大专", "clear_meme": True, "existing_index": 1,
            "post_numbers": [1], "explanation": "戏称",
        }
        for bad in (
            dict(group, existing_index=0), dict(group, name="无关梗"),
            dict(group, post_numbers=[2]), dict(group, post_numbers=[1, 1]),
        ):
            with (
                self.subTest(bad=bad),
                patch.object(llm, "generate", return_value=json.dumps({"candidates": [bad]})),
                self.assertRaises(llm.ModelError),
            ):
                heat.verify(items, posts, "api")
