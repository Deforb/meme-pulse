"""手动运行的 B 站实测，不保存视频、逐字稿或榜单。"""

import asyncio
import os
import re
import subprocess
import sys
import tempfile
import traceback
from contextlib import aclosing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from bili_understanding import BilibiliClient, Settings
from bili_understanding.bilibili import SubtitleUnavailable
from bili_understanding.transcript import TranscriptPipeline

from memepulse import auth, heat, source
from memepulse.discovery import UPLOADERS, Discovery
from memepulse.models import Meme


def report(label: str, result: str) -> None:
    """实时写入日志和工作流摘要。"""
    line = f"- **{label}** {result}"
    print(line)
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as file:
            print(line, file=file)


@contextmanager
def check(label: str, failures: list[str]) -> Iterator[list[str]]:
    """隔离各项错误，只输出类型和状态码，避免泄露请求内容。"""
    details: list[str] = []
    print(f"正在验证 {label}")
    try:
        yield details
    except Exception as exc:
        failures.append(label)
        codes = re.findall(r"(?:HTTP|code|状态码)[ =：:]*-?\d{2,6}", str(exc))
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            codes.extend(re.findall(r"HTTP Error \d{3}|-352|-412", exc.stderr.decode(errors="replace")))
        if isinstance(exc, source.SourceError) and str(exc).startswith("搜索页"):
            codes.append("搜索页失败，未请求搜索 API")
        if label.startswith("Whisper"):
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            codes.append(f"{Path(frame.filename).name}:{frame.lineno} {frame.name}")
            if isinstance(exc, TypeError):
                codes.append(str(exc)[:180])
        report(label, f"失败 {type(exc).__name__} {' '.join(codes)}")
        return
    report(label, "通过 " + " ".join(details))


async def probe_video(client: BilibiliClient, failures: list[str]) -> str:
    """读取两位 UP 主各一条投稿，优先用第一条实测字幕与音频。"""
    bvids: list[str] = []
    for uid in UPLOADERS:
        with check(f"投稿 {uid}", failures) as details:
            items = [bv async for bv in client.iter_submissions(uid, limit=1)]
            bvids.append(items[0])
            details.append(items[0])
        await asyncio.sleep(2)

    with check("综合热门首页", failures) as details:
        posts, _ = source.parse_page(source._request_page(f"{source._ENDPOINT}?pn=1&ps=20"))
        bvids.append(posts[0].bvid)
        details.append(f"{len(posts)} 条")

    if not bvids:
        report("详情、字幕和下载", "跳过，无可用视频")
        return ""
    bvid = bvids[0]
    if not re.fullmatch(r"BV[a-zA-Z0-9]{10}", bvid):
        raise ValueError("无效视频编号")
    with check(f"详情 {bvid}", failures) as details:
        parts = await client.resolve_parts(bvid)
        part = parts[0]
        details.append(f"{len(parts)} 个分 P")
    if "详情 " + bvid in failures:
        report("第一 P 中文字幕", "跳过，详情失败")
        return bvid
    with check("第一 P 中文字幕", failures) as subtitle:
        try:
            transcript = await client.fetch_native_subtitle(part, language="zh")
        except SubtitleUnavailable as exc:
            if exc.reason_kind not in {"unavailable", "need_login"}:
                raise
            report("字幕正文", f"未验证，{exc.reason_kind}")
            subtitle.append("仅元数据请求")
        else:
            subtitle.append(f"{len(transcript.segments)} 段")
    return bvid


def cookie_args(directory: Path, cookie: str) -> list[str]:
    """将请求头转换为仅限 B 站域名的临时 Netscape 文件。"""
    if not cookie:
        return []
    if any(char in cookie for char in "\r\n\t"):
        raise ValueError("Cookie 包含控制字符")
    path = directory / "cookies.txt"
    path.touch(mode=0o600, exist_ok=False)
    with path.open("w", encoding="utf-8") as file:
        print("# Netscape HTTP Cookie File", file=file)
        for item in cookie.split(";"):
            if not item.strip():
                continue
            name, separator, value = item.strip().partition("=")
            if not name or not separator:
                raise ValueError("Cookie 格式错误")
            print(".bilibili.com", "TRUE", "/", "TRUE", "0", name, value, sep="\t", file=file)
    return ["--cookies", str(path)]


async def probe_audio(directory: Path, bvid: str, failures: list[str], cookie: str) -> None:
    """下载第一 P 并截取一分钟，下载不可用时单独测试合成中文。"""
    audio = directory / "sample.wav"
    origin = "合成中文"
    if bvid:
        with check("yt-dlp 音频与 FFmpeg", failures):
            args = cookie_args(directory, cookie)
            report("yt-dlp", "使用临时 Cookie 文件" if args else "匿名下载")
            subprocess.run([
                sys.executable, "-m", "yt_dlp", "--no-playlist", "-f", "bestaudio/best",
                *args,
                "--max-filesize", "100M", "--retries", "0", "-o", "media.%(ext)s",
                f"https://www.bilibili.com/video/{bvid}?p=1",
            ], cwd=directory, check=True, timeout=180, capture_output=True,
                env={k: v for k, v in os.environ.items() if k != "BILIBILI_COOKIE"})
            subprocess.run([
                "ffmpeg", "-v", "error", "-i", str(next(directory.glob("media.*"))),
                "-t", "60", "-ar", "16000", "-ac", "1", str(audio),
            ], check=True, timeout=90)
            origin = "B 站音频"

    with check(f"Whisper small（{origin}）", failures) as details:
        if origin == "合成中文":
            subprocess.run(["espeak-ng", "-v", "cmn", "-w", str(audio),
                            "大家好，欢迎收看今天的节目。我们正在测试中文语音识别。"],
                           check=True, timeout=15)
        from huggingface_hub import snapshot_download

        # 显式下载，区分模型仓库访问错误和本地推理错误。
        model = snapshot_download("Systran/faster-whisper-small", allow_patterns=[
            "model.bin", "config.json", "tokenizer.json", "vocabulary.*", "preprocessor_config.json",
        ])
        print("Whisper small 模型就绪")
        result = await TranscriptPipeline(asr_device="cpu")._transcribe_locally(audio, model, "zh")
        count = sum(len(segment.text.strip()) for segment in result.segments)
        if not count:
            raise ValueError("转写为空")
        details.append(f"{len(result.segments)} 段，{count} 字符")


async def main() -> int:
    """执行独立探测，任一必测项失败时返回非零状态。"""
    failures: list[str] = []
    cookie = Settings().bilibili_cookie
    if cookie:
        with check("登录", failures):
            if auth.check_cookie():
                raise RuntimeError("登录未确认")
    else:
        report("登录", "跳过，未配置 Cookie")
    async with aclosing(BilibiliClient(cookie=cookie)) as client:
        bvid = await probe_video(client, failures)
    with check("搜索页与搜索接口", failures) as details:
        query = Discovery(Meme("probe", "什么梗"), (), ())
        posts = heat.search([query], datetime.now(timezone.utc))
        details.append(f"近期初筛 {len(posts)} 条")
    with tempfile.TemporaryDirectory() as temp:
        await probe_audio(Path(temp), bvid, failures, cookie)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
