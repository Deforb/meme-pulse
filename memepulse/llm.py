"""OpenAI 兼容 Chat Completions 传输层。"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, urlsplit

from dotenv import dotenv_values

_TIMEOUT_SECONDS: int = 90
_ENDPOINT_SUFFIX: str = "/chat/completions"


class ModelError(RuntimeError):
    """LLM 配置、传输或响应异常。"""


def validate_config() -> None:
    """校验 LLM 环境与 `.env` 配置，联网前抛出 ModelError。"""
    _load_config()


def has_config() -> bool:
    """判断进程环境或当前目录 `.env` 是否提供任一非空模型项。"""
    return any(value.strip() for value in _read_config_values())


def _read_config_values() -> tuple[str, str, str]:
    """读取当前目录 `.env` 并合并进程环境，返回三个模型配置项；失败抛出 ModelError。"""
    try:
        file_values = dotenv_values(Path.cwd() / ".env", encoding="utf-8-sig", interpolate=False)
    except (OSError, UnicodeError):
        file_values = None
    if file_values is None:
        raise ModelError("读取 .env 配置失败")
    # 进程环境优先，显式空值同样覆盖文件。
    values: list[str] = []
    for key in ("MEMEPULSE_BASE_URL", "MEMEPULSE_MODEL", "MEMEPULSE_API_KEY"):
        values.append(os.environ[key] if key in os.environ else file_values.get(key) or "")
    return values[0], values[1], values[2]


def _load_config() -> tuple[str, str, int, str, str, str]:
    """读取并校验 LLM 配置，返回连接参数；配置缺失或非法时抛出 ModelError。"""
    base_url, model, api_key = _read_config_values()
    if not (base_url.strip() and model.strip() and api_key.strip()):
        raise ModelError("缺少必填环境变量 MEMEPULSE_BASE_URL/MEMEPULSE_MODEL/MEMEPULSE_API_KEY")
    # 认证头只接受可见 ASCII，避免换行注入或编码异常。
    if any(not 0x21 <= ord(char) <= 0x7E for char in api_key):
        raise ModelError("MEMEPULSE_API_KEY 非法")
    # 基址不得含空白或控制字符。
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in base_url):
        raise ModelError("MEMEPULSE_BASE_URL 非法")
    try:
        parsed = urlsplit(base_url)
        port = parsed.port
        host = (parsed.hostname or "").lower()
    except ValueError:
        raise ModelError("MEMEPULSE_BASE_URL 非法") from None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or parsed.username is not None or parsed.password is not None:
        raise ModelError("MEMEPULSE_BASE_URL 协议或用户信息非法")
    if parsed.query or parsed.fragment or "?" in base_url or "#" in base_url:
        raise ModelError("MEMEPULSE_BASE_URL 不得包含查询或片段")
    if not host or not host.strip(".") or not host.isascii() or any(char in host for char in "/\\?#@[]"):
        raise ModelError("MEMEPULSE_BASE_URL 主机为空或非法")
    port_text = parsed.netloc.rpartition(":")[2]
    bad_port = port is not None and not (1 <= port <= 65535 and port_text.isascii() and port_text.isdigit())
    if parsed.netloc.endswith(":") or bad_port:
        raise ModelError("MEMEPULSE_BASE_URL 端口非法")
    try:
        if ":" in host or parsed.netloc.startswith("["):
            ipaddress.IPv6Address(host)
        is_local = host in {"localhost", "localhost."}
        if scheme == "http" and not is_local and not ipaddress.ip_address(host).is_loopback:
            raise ModelError("MEMEPULSE_BASE_URL 仅允许 HTTPS 或回环 HTTP")
    except ValueError:
        raise ModelError("MEMEPULSE_BASE_URL 主机非法或非回环地址必须使用 HTTPS") from None
    resolved_port = port if port is not None else (443 if scheme == "https" else 80)
    # 去除尾斜杠后仅追加一次 /chat/completions。
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~").rstrip("/")
    if not path.endswith(_ENDPOINT_SUFFIX):
        path = f"{path}{_ENDPOINT_SUFFIX}"
    return scheme, host, resolved_port, path, model, api_key


def generate(prompt: str, schema: dict[str, object]) -> str:
    """调用非流式 Chat Completions 并返回原始 message.content。

    Args:
        prompt: 传给 user 消息的整批提示词。
        schema: 要求模型遵守的 JSON Schema。

    Returns:
        原始 message.content 文本，不在此处解析业务 JSON。

    Raises:
        ModelError: 配置、网络、HTTP 或响应异常时抛出。
    """
    if not isinstance(prompt, str) or not isinstance(schema, dict):
        raise ModelError("LLM 输入参数非法")
    scheme, host, port, path, model, api_key = _load_config()
    try:
        schema_text = json.dumps(schema, ensure_ascii=False)
        system = f"只输出 JSON，不要输出 Markdown、代码块或额外文字。\nJSON Schema:\n{schema_text}"
        payload: dict[str, object] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        raise ModelError("LLM 请求体无法序列化") from None
    conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    try:
        with closing(conn_cls(host, port, timeout=_TIMEOUT_SECONDS)) as conn:
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            conn.request("POST", path, body=body, headers=headers)
            response = conn.getresponse()
            status = response.status
            if not 200 <= status < 300:
                raise ModelError(f"LLM 请求失败: HTTP {status}")
            raw_body = response.read()
    except (OSError, http.client.HTTPException, ValueError):
        raise ModelError("LLM 网络请求失败") from None
    try:
        data: object = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ModelError("LLM 响应不是合法 JSON") from None
    if not isinstance(data, dict) or data.get("error") is not None:
        raise ModelError("LLM 响应错误或结构异常")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ModelError("LLM 响应缺少有效 choices")
    choice = choices[0]
    if choice.get("finish_reason") != "stop":
        raise ModelError("LLM 响应被截断、拒绝或未正常结束")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ModelError("LLM 响应缺少有效 message")
    content = message.get("content")
    if message.get("refusal") not in (None, "") or not isinstance(content, str) or not content.strip():
        raise ModelError("LLM 拒绝请求，或返回内容为空/异常")
    return content
