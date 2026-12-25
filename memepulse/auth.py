"""单次检查 B 站登录状态，不参与投稿采集或冷却管理。"""

import httpx
from bili_understanding import Settings
from bili_understanding.bilibili import _NAV_ENDPOINT, _USER_AGENT


def check_cookie() -> int:
    """用与投稿模块相同的 Cookie 和客户端标识查询登录状态。

    Returns:
        0 表示已登录，1 表示未登录，2 表示配置、访问限制或网络导致无法判断。
    """
    try:
        settings = Settings()
    except (OSError, ValueError):
        print("无法读取 B 站配置，请检查 .env")
        return 2
    if not settings.bilibili_cookie:
        print("未配置 BILIBILI_COOKIE，未发送请求")
        return 2

    # 只请求登录状态，不调用投稿批量入口，也不跟随跳转或重试。
    try:
        response = httpx.get(
            _NAV_ENDPOINT,
            headers={
                "Cookie": settings.bilibili_cookie,
                "Referer": "https://www.bilibili.com/",
                "User-Agent": _USER_AGENT,
            },
            timeout=settings.request_timeout,
            follow_redirects=False,
        )
    except (httpx.HTTPError, OSError, ValueError):
        print("登录检查请求失败，请检查网络和 Cookie 格式")
        return 2

    if response.status_code != 200:
        print(f"登录接口返回 HTTP {response.status_code}，无法判断登录状态")
        return 2
    try:
        payload: object = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        print("登录接口响应异常，无法判断登录状态")
        return 2

    code = payload["code"]
    data = payload.get("data")
    logged_in = data.get("isLogin") if isinstance(data, dict) else None
    if code == 0 and logged_in is True:
        print("B 站已确认登录（code=0，isLogin=true）")
        return 0
    if code == -101 or (code == 0 and logged_in is False):
        print(f"B 站未确认登录（code={code}），请检查 BILIBILI_COOKIE")
        return 1
    print(f"登录接口返回 code={code}，无法判断登录状态")
    return 2
