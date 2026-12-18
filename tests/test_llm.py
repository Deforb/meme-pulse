"""OpenAI 兼容 LLM 客户端的本机回环与 .env 测试。"""

from __future__ import annotations

import http.server
import json
import os
import socket
import tempfile
import threading
import unittest
from collections.abc import Iterator
from contextlib import chdir, contextmanager
from functools import partial
from pathlib import Path
from unittest.mock import patch

from memepulse import llm

_API_KEY = "sk-test-local-secret-7f3c"
_MODEL = "offline-test-model"
_RESPONSE_SECRET = "provider-response-secret-9a4e"
_QUOTED_API_KEY = "sk-file-#quoted-key"
_ENV_NAMES: tuple[str, ...] = ("MEMEPULSE_BASE_URL", "MEMEPULSE_MODEL", "MEMEPULSE_API_KEY")
_PROXY_ENV: dict[str, str] = {
    "NO_PROXY": "127.0.0.1,localhost,::1",
    "no_proxy": "127.0.0.1,localhost,::1",
}
_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"candidates": {"type": "array", "items": {"type": "object"}}},
    "required": ["candidates"],
    "additionalProperties": False,
}


def _model_env(base_url: str) -> dict[str, str]:
    """构造带本机代理绕过的模型配置环境。"""
    return {
        **_PROXY_ENV,
        "MEMEPULSE_BASE_URL": base_url,
        "MEMEPULSE_MODEL": _MODEL,
        "MEMEPULSE_API_KEY": _API_KEY,
    }


def _write_dotenv(directory: Path, text: str, *, bom: bool = False) -> None:
    """写入测试用 .env，可选 UTF-8 BOM。"""
    prefix = b"\xef\xbb\xbf" if bom else b""
    (directory / ".env").write_bytes(prefix + text.encode("utf-8"))


def _exception_text(exc: BaseException) -> str:
    """拼接异常及原因链文本，用于检查敏感信息泄漏。"""
    parts: list[str] = []
    current: BaseException | None = exc
    while current is not None:
        parts.append(str(current))
        current = current.__cause__ or current.__context__
    return "\n".join(parts)


@contextmanager
def _no_network() -> Iterator[None]:
    """阻止测试意外解析域名或建立网络连接。"""
    with (
        patch.object(socket, "create_connection", side_effect=AssertionError("不应联网")),
        patch.object(socket, "getaddrinfo", side_effect=AssertionError("不应解析域名")),
    ):
        yield


def _respond(
    server: _MockModelServer,
    payload: object = None,
    *,
    status: int = 200,
    raw: bytes | None = None,
    length: int | None = None,
) -> None:
    """设置模拟服务的下一次响应并清空请求记录。"""
    body = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    server.response = (status, body, length)
    server.requests.clear()


def _chat_response(content: object, *, finish_reason: object = "stop", refusal: object = None) -> dict[str, object]:
    """构造 OpenAI 兼容 Chat Completions 响应体。"""
    message: dict[str, object] = {"role": "assistant", "content": content}
    if refusal is not None:
        message["refusal"] = refusal
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }


class _MockModelServer(http.server.HTTPServer):
    """只监听 127.0.0.1 动态端口的模拟模型服务。"""

    allow_reuse_address = True

    def __init__(self) -> None:
        """绑定本机动态端口并初始化状态。"""
        super().__init__(("127.0.0.1", 0), _MockModelHandler)
        self.response: tuple[int, bytes, int | None] = (200, b"{}", None)
        self.requests: list[dict[str, object]] = []


class _MockModelHandler(http.server.BaseHTTPRequestHandler):
    """记录 POST 请求并返回预设响应。"""

    def do_POST(self) -> None:
        """处理 POST 请求。"""
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload: object = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None

        server = self.server
        assert isinstance(server, _MockModelServer)
        server.requests.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization", ""),
                "content_type": self.headers.get("Content-Type", ""),
                "payload": payload,
            }
        )
        status, body, declared = server.response
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body) if declared is None else declared))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format: str, *args: object) -> None:
        """关闭默认访问日志。"""


class _LoopbackTestCase(unittest.TestCase):
    """在临时工作目录和 127.0.0.1 动态端口模拟服务下运行测试。"""

    def setUp(self) -> None:
        """创建临时目录并启动模拟模型服务。"""
        self.temp_dir: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.temp_dir))
        self.server = _MockModelServer()
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self) -> None:
        """停止模拟模型服务并释放端口。"""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _base_url(self, path: str = "/v1") -> str:
        """返回模拟服务的本机地址。"""
        return f"http://127.0.0.1:{self.server.server_port}{path}"


class ModelConfigTestCase(_LoopbackTestCase):
    """验证 ModelError、配置预检、URL 安全与 .env 作用域。"""

    def test_validate_config_urls_and_required_values(self) -> None:
        """HTTPS/loopback 合法，缺变量、空值与非安全地址应拒绝。"""
        self.assertTrue(issubclass(llm.ModelError, RuntimeError))
        url_cases = (
            ("https://api.example.invalid/v1", True),
            ("http://127.0.0.1:8765/v1", True),
            ("http://localhost:8765/v1", True),
            ("http://[::1]:8765/v1", True),
            ("http://example.invalid/v1", False),
            ("http://127.0.0.1.example.invalid/v1", False),
            ("http://127.0.0.1@example.invalid/v1", False),
            ("ftp://127.0.0.1/v1", False),
            ("not-a-url", False),
            ("https:///v1", False),
        )
        for base_url, allowed in url_cases:
            with self.subTest(base_url=base_url), patch.dict(os.environ, _model_env(base_url), clear=True), _no_network():
                if not allowed:
                    with self.assertRaises(llm.ModelError) as raised:
                        llm.validate_config()
                    self.assertNotIn(_API_KEY, _exception_text(raised.exception))
                    continue
                self.assertTrue(llm.has_config())
                self.assertIsNone(llm.validate_config())

        valid_env = _model_env("http://127.0.0.1:8765/v1")
        with patch.dict(os.environ, _PROXY_ENV, clear=True), _no_network(), self.assertRaises(llm.ModelError):
            llm.validate_config()
        for name in _ENV_NAMES:
            for value in (None, "", "   "):
                env = dict(valid_env)
                if value is None:
                    env.pop(name)
                else:
                    env[name] = value
                with self.subTest(name=name, value=value), patch.dict(os.environ, env, clear=True), _no_network():
                    with self.assertRaises(llm.ModelError) as raised:
                        llm.validate_config()
                    self.assertNotIn(_API_KEY, _exception_text(raised.exception))

    def test_dotenv_preflight_scope_and_empty_cases(self) -> None:
        """.env 仅在当前目录生效；部分配置预检失败，空配置与父级 .env 不算配置。"""
        partial_dir = self.temp_dir / "partial"
        partial_dir.mkdir()
        _write_dotenv(partial_dir, "MEMEPULSE_MODEL=file-model\n")
        with patch.dict(os.environ, _PROXY_ENV, clear=True), _no_network(), chdir(partial_dir):
            before = dict(os.environ)
            self.assertTrue(llm.has_config())
            for target in (llm.validate_config, partial(llm.generate, "prompt", _SCHEMA)):
                with self.assertRaises(llm.ModelError):
                    target()
            self.assertEqual(dict(os.environ), before)

        parent_dotenv = (
            "MEMEPULSE_BASE_URL=https://api.example.invalid/v1\n"
            "MEMEPULSE_MODEL=file-model\nMEMEPULSE_API_KEY=file-key\n"
        )
        cases = (
            ("missing", None, False),
            ("empty", "", False),
            ("blank", "MEMEPULSE_BASE_URL=\nMEMEPULSE_MODEL=   \nMEMEPULSE_API_KEY=\n", False),
            ("comments", "# 注释\n\n", False),
            ("parent-only", parent_dotenv, True),
        )
        for name, text, parent_only in cases:
            root = self.temp_dir / name
            cwd = root / "child" if parent_only else root
            cwd.mkdir(parents=True)
            if text is not None:
                _write_dotenv(root, text)
            with self.subTest(case=name), patch.dict(os.environ, _PROXY_ENV, clear=True), _no_network(), chdir(cwd):
                self.assertFalse(llm.has_config())
                with self.assertRaises(llm.ModelError):
                    llm.validate_config()

    def test_dotenv_permission_and_encoding_errors_do_not_leak_key(self) -> None:
        """.env 无权限或非 UTF-8 时应安全报错且不泄漏密钥。"""
        bad_dir = self.temp_dir / "bad-encoding"
        bad_dir.mkdir()
        (bad_dir / ".env").write_bytes(
            b"MEMEPULSE_API_KEY=" + _API_KEY.encode("utf-8") + b"\n\xff\xfe"
        )
        with patch.dict(os.environ, _PROXY_ENV, clear=True), _no_network(), chdir(bad_dir):
            targets = (llm.has_config, llm.validate_config, partial(llm.generate, "prompt", _SCHEMA))
            for target in targets:
                with self.assertRaises(llm.ModelError) as raised:
                    target()
                self.assertNotIn(_API_KEY, _exception_text(raised.exception))

        denied_dir = self.temp_dir / "denied"
        denied_dir.mkdir()
        _write_dotenv(
            denied_dir,
            "MEMEPULSE_BASE_URL=https://api.example.invalid/v1\n"
            "MEMEPULSE_MODEL=file-model\n"
            f"MEMEPULSE_API_KEY={_API_KEY}\n",
        )
        error = PermissionError(f"permission denied: {_API_KEY}")
        with patch.dict(os.environ, _PROXY_ENV, clear=True), _no_network(), chdir(denied_dir):
            with (
                patch.object(Path, "read_text", side_effect=error),
                patch.object(Path, "open", side_effect=error),
                patch("builtins.open", side_effect=error),
            ):
                targets = (llm.has_config, llm.validate_config, partial(llm.generate, "prompt", _SCHEMA))
                for target in targets:
                    with self.assertRaises(llm.ModelError) as raised:
                        target()
                    self.assertNotIn(_API_KEY, _exception_text(raised.exception))


class DotenvRequestTestCase(_LoopbackTestCase):
    """验证 .env 解析值、进程环境优先级与本机请求字段。"""

    def test_dotenv_only_and_quoted_bom_values_send_request_fields(self) -> None:
        """纯 .env 及带 BOM、引号、注释的 .env 都应正确用于请求。"""
        content = '{"candidates":[]}'
        base_url = self._base_url()
        plain = (
            f"MEMEPULSE_BASE_URL={base_url}\n"
            "MEMEPULSE_MODEL=file-model\n"
            "MEMEPULSE_API_KEY=file-key\n"
        )
        quoted = (
            f"MEMEPULSE_BASE_URL={base_url} # 行尾注释\n"
            "# 整行注释\n"
            'MEMEPULSE_MODEL="quoted-model"\n'
            f"MEMEPULSE_API_KEY='{_QUOTED_API_KEY}'\n"
        )
        cases = (
            ("plain", plain, False, "file-model", "file-key"),
            ("bom-quotes-comments", quoted, True, "quoted-model", _QUOTED_API_KEY),
        )
        for name, dotenv_text, bom, expected_model, expected_key in cases:
            case_dir = self.temp_dir / name
            case_dir.mkdir()
            _write_dotenv(case_dir, dotenv_text, bom=bom)
            _respond(self.server, _chat_response(content))
            with self.subTest(case=name):
                with patch.dict(os.environ, _PROXY_ENV, clear=True), chdir(case_dir):
                    before = dict(os.environ)
                    self.assertTrue(llm.has_config())
                    self.assertEqual(dict(os.environ), before)
                    self.assertIsNone(llm.validate_config())
                    self.assertEqual(llm.generate("prompt", _SCHEMA), content)
                    self.assertEqual(dict(os.environ), before)
                record = self.server.requests[0]
                body = record["payload"]
                self.assertIsInstance(body, dict)
                self.assertEqual(record["path"], "/v1/chat/completions")
                self.assertEqual(record["authorization"], f"Bearer {expected_key}")
                self.assertEqual(body.get("model"), expected_model)

    def test_process_env_overrides_dotenv_including_empty_string(self) -> None:
        """进程环境优先于 .env，空串也覆盖文件值且不写回 os.environ。"""
        base_url = self._base_url()
        _write_dotenv(
            self.temp_dir,
            f"MEMEPULSE_BASE_URL={base_url}\n"
            "MEMEPULSE_MODEL=file-model\n"
            "MEMEPULSE_API_KEY=file-key\n",
        )
        content = '{"candidates":[]}'
        _respond(self.server, _chat_response(content))
        env = {**_PROXY_ENV, "MEMEPULSE_MODEL": "env-model", "MEMEPULSE_API_KEY": "env-key"}
        with patch.dict(os.environ, env, clear=True):
            before = dict(os.environ)
            self.assertTrue(llm.has_config())
            self.assertIsNone(llm.validate_config())
            self.assertEqual(llm.generate("prompt", _SCHEMA), content)
            self.assertEqual(dict(os.environ), before)
            self.assertNotIn("MEMEPULSE_BASE_URL", os.environ)

        record = self.server.requests[0]
        body = record["payload"]
        self.assertIsInstance(body, dict)
        self.assertEqual(record["path"], "/v1/chat/completions")
        self.assertEqual(record["authorization"], "Bearer env-key")
        self.assertEqual(body.get("model"), "env-model")

        request_count = len(self.server.requests)
        cases = (
            ("all-empty", {**_PROXY_ENV, **{name: "" for name in _ENV_NAMES}}, False),
            (
                "empty-key",
                {**_PROXY_ENV, "MEMEPULSE_MODEL": "env-model", "MEMEPULSE_API_KEY": ""},
                True,
            ),
        )
        for name, process_env, expected_has_config in cases:
            with self.subTest(case=name), patch.dict(os.environ, process_env, clear=True), _no_network():
                before = dict(os.environ)
                self.assertEqual(llm.has_config(), expected_has_config)
                for target in (llm.validate_config, partial(llm.generate, "prompt", _SCHEMA)):
                    with self.assertRaises(llm.ModelError):
                        target()
                self.assertEqual(dict(os.environ), before)
        self.assertEqual(len(self.server.requests), request_count)


class ModelGenerateTestCase(_LoopbackTestCase):
    """验证本机 OpenAI 兼容请求、响应解析与错误边界。"""

    def _assert_bad_response(
        self,
        *,
        payload: object = None,
        raw: bytes | None = None,
        status: int = 200,
        length: int | None = None,
    ) -> None:
        """断言异常响应触发 ModelError 且不泄漏密钥或响应体。"""
        _respond(self.server, payload, status=status, raw=raw, length=length)
        with self.assertRaises(llm.ModelError) as raised:
            llm.generate("prompt", _SCHEMA)
        text = _exception_text(raised.exception)
        self.assertTrue(text.strip())
        self.assertNotIn(_API_KEY, text)
        self.assertNotIn(_RESPONSE_SECRET, text)

    def test_generate_posts_json_mode_request_and_returns_content(self) -> None:
        """v1 基址和完整路径都应 POST 正确的模型、Bearer、JSON mode 与 schema。"""
        cases = (
            ("/v1", "/v1/chat/completions"),
            ("/v1/", "/v1/chat/completions"),
            ("/v1/chat/completions", "/v1/chat/completions"),
        )
        prompt = "只输出符合给定 JSON Schema 的候选结果。"
        content = '{"candidates":[{"name":"测试梗"}]}'
        schema_texts = (
            json.dumps(_SCHEMA, ensure_ascii=False),
            json.dumps(_SCHEMA, ensure_ascii=False, separators=(",", ":")),
        )
        for base_path, expected_path in cases:
            with self.subTest(base_path=base_path):
                _respond(self.server, _chat_response(content))
                with patch.dict(os.environ, _model_env(self._base_url(base_path)), clear=True):
                    result = llm.generate(prompt, _SCHEMA)
                self.assertEqual(result, content)
                self.assertEqual(len(self.server.requests), 1)
                record = self.server.requests[0]
                self.assertEqual(record["path"], expected_path)
                self.assertEqual(record["authorization"], f"Bearer {_API_KEY}")
                self.assertTrue(
                    str(record["content_type"]).lower().startswith("application/json")
                )
                body = record["payload"]
                self.assertIsInstance(body, dict)
                self.assertEqual(body.get("model"), _MODEL)
                messages = body.get("messages")
                self.assertIsInstance(messages, list)
                prompt_texts = [
                    m["content"]
                    for m in messages
                    if isinstance(m, dict) and isinstance(m.get("content"), str)
                ]
                self.assertTrue(any(prompt in text for text in prompt_texts))
                response_format = body.get("response_format")
                self.assertIsInstance(response_format, dict)
                self.assertEqual(response_format.get("type"), "json_object")
                combined = "\n".join(prompt_texts)
                self.assertTrue(any(text in combined for text in schema_texts))

    def test_generate_preflights_missing_config_and_unsafe_url(self) -> None:
        """generate 在联网前应拒绝缺变量或非安全地址。"""
        _respond(self.server, _chat_response('{"candidates":[]}'))
        partial_env = {
            **_PROXY_ENV,
            "MEMEPULSE_BASE_URL": self._base_url(),
            "MEMEPULSE_MODEL": _MODEL,
        }
        with (
            patch.dict(os.environ, partial_env, clear=True),
            _no_network(),
            self.assertRaises(llm.ModelError),
        ):
            llm.generate("prompt", _SCHEMA)
        self.assertEqual(self.server.requests, [])

        with (
            patch.dict(os.environ, _model_env("http://example.invalid/v1"), clear=True),
            _no_network(),
        ):
            with self.assertRaises(llm.ModelError) as raised:
                llm.generate("prompt", _SCHEMA)
            self.assertNotIn(_API_KEY, _exception_text(raised.exception))
        self.assertEqual(self.server.requests, [])

    def test_generate_rejects_non_2xx_without_leaking_secrets(self) -> None:
        """非 2xx 响应应抛出 ModelError，且不泄漏密钥或上游响应体。"""
        error_body = json.dumps(
            {"error": {"message": f"{_RESPONSE_SECRET} key=Bearer {_API_KEY}"}},
            ensure_ascii=False,
        ).encode("utf-8")
        with patch.dict(os.environ, _model_env(self._base_url()), clear=True):
            for status in (400, 401, 429, 500):
                with self.subTest(status=status):
                    self._assert_bad_response(raw=error_body, status=status)

    def test_generate_rejects_truncated_and_refused_responses(self) -> None:
        """模型截断、内容过滤、拒答字段和 HTTP 截断都应抛出 ModelError。"""
        valid_content = '{"candidates":[]}'
        cases = (
            ("finish-length", _chat_response(valid_content, finish_reason="length")),
            ("content-filter", _chat_response(valid_content, finish_reason="content_filter")),
            ("refusal-field", _chat_response(valid_content, refusal=f"无法协助 {_RESPONSE_SECRET}")),
        )
        partial_body = (
            '{"choices":[{"message":{"content":"' + _RESPONSE_SECRET
        ).encode("utf-8")
        with patch.dict(os.environ, _model_env(self._base_url()), clear=True):
            for name, payload in cases:
                with self.subTest(case=name):
                    self._assert_bad_response(payload=payload)
            with self.subTest(case="http-truncated"):
                self._assert_bad_response(
                    raw=partial_body,
                    length=len(partial_body) + 64,
                )

    def test_generate_rejects_malformed_responses_without_leaking_body(self) -> None:
        """非法 JSON、结构缺失或 content 异常都应报错且不回显响应体。"""
        malformed = (
            ("invalid-json", f'{{"id":"{_RESPONSE_SECRET}"'.encode("utf-8")),
            ("non-object", json.dumps([_RESPONSE_SECRET]).encode("utf-8")),
            ("missing-choices", json.dumps({"id": _RESPONSE_SECRET}).encode("utf-8")),
            ("empty-choices", json.dumps({"id": _RESPONSE_SECRET, "choices": []}).encode("utf-8")),
            (
                "missing-message",
                json.dumps(
                    {"id": _RESPONSE_SECRET, "choices": [{"finish_reason": "stop"}]}
                ).encode("utf-8"),
            ),
            (
                "null-content",
                json.dumps(_chat_response(None) | {"id": _RESPONSE_SECRET}).encode("utf-8"),
            ),
            (
                "non-string-content",
                json.dumps(_chat_response(123) | {"id": _RESPONSE_SECRET}).encode("utf-8"),
            ),
            (
                "blank-content",
                json.dumps(_chat_response("   ") | {"id": _RESPONSE_SECRET}).encode("utf-8"),
            ),
            ("invalid-utf8", b"\xff" + _RESPONSE_SECRET.encode("utf-8")),
        )
        with patch.dict(os.environ, _model_env(self._base_url()), clear=True):
            for name, body in malformed:
                with self.subTest(case=name):
                    self._assert_bad_response(raw=body)


if __name__ == "__main__":
    unittest.main()
