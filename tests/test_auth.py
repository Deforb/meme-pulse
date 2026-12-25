"""独立登录检查的离线回归测试。"""

import io
import os
import sqlite3
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx
from bili_understanding import Repository

from memepulse import __main__ as cli
from memepulse import auth


class CookieCheckTests(unittest.TestCase):
    """登录检查只访问一次登录接口，与投稿数据库和模型配置无关。"""

    def setUp(self) -> None:
        """禁止连接数据库、采集和真实网络。"""
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {
            "BILIBILI_COOKIE": "SESSDATA=test-secret",
            "MEMEPULSE_UP_LIMIT_1544008396": "invalid",
            "MEMEPULSE_API_KEY": "incomplete",
        }, clear=True))
        self.enterContext(patch.object(sqlite3, "connect", side_effect=AssertionError))
        self.enterContext(patch.object(Repository, "get_uploader_cooldown_until", side_effect=AssertionError))
        self.enterContext(patch.object(Repository, "extend_uploader_cooldown", side_effect=AssertionError))
        self.get = self.enterContext(patch.object(auth.httpx, "get"))

    def test_login_independent_of_database(self) -> None:
        """登录成功时只传给固定站内端点，不打印凭据。"""
        self.get.return_value = httpx.Response(200, json={"code": 0, "data": {"isLogin": True}})
        self.assertEqual(cli.main(["check-cookie"]), 0)
        self.get.assert_called_once()
        args, kwargs = self.get.call_args
        self.assertEqual(args, ("https://api.bilibili.com/x/web-interface/nav",))
        self.assertEqual(kwargs["headers"]["Cookie"], "SESSDATA=test-secret")
        self.assertFalse(kwargs["follow_redirects"])
        self.assertIn("isLogin=true", self.output.getvalue())
        self.assertNotIn("test-secret", self.output.getvalue())

    def test_restricted_and_invalid_responses_do_not_mean_logged_out(self) -> None:
        """登录失效与网络异常、限流等不可判定状态使用不同退出码。"""
        for response, expected in (
            (httpx.Response(200, json={"code": -101}), 1),
            (httpx.Response(200, json={"code": 0, "data": {"isLogin": False}}), 1),
            (httpx.Response(200, json={"code": -352}), 2),
            (httpx.Response(412), 2),
            (httpx.Response(429), 2),
            (httpx.Response(200, text="not json"), 2),
        ):
            with self.subTest(response=response):
                self.get.reset_mock()
                self.get.return_value = response
                self.assertEqual(cli.main(["check-cookie"]), expected)
                self.get.assert_called_once()

    def test_missing_cookie_does_not_send(self) -> None:
        """未配置登录信息时不发送请求。"""
        os.environ["BILIBILI_COOKIE"] = ""
        self.assertEqual(cli.main(["check-cookie"]), 2)
        self.get.assert_not_called()
