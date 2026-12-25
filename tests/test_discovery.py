"""固定逐字稿样本，离线验证投稿提取与发现位置。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bili_understanding import Transcript, TranscriptSegment, VideoInfo

from memepulse import discovery, llm
from memepulse.models import Meme
from memepulse.source import SourceError

PROFILE = {
    "meaning": "用反差调侃游戏中的琐事", "scenarios": ["调侃游戏任务"],
    "entities": ["示例游戏"], "examples": ["今天又要组装家具"],
    "keywords": ["示例游戏 家具"], "variants": ["家具模拟器"],
}


def make_clip(
    title: str = "【梗百科】毁灭大专是啥梗？",
    speech: str = "毁灭大砖",
    bvid: str = "BV1JVUDzjE7t",
    source: str = "faster_whisper",
) -> discovery.Clip:
    """生成含明确秒数、分 P 和视频信息的短逐字稿。"""
    video = VideoInfo(
        bvid=bvid, aid=123, title=title, owner="作者<&>", duration=90,
        part_number=2, part_title="节目", page_url="", cover_url="",
    )
    transcript = Transcript(
        source=source, language="zh",
        segments=[
            TranscriptSegment(start=0, end=4, text="本地逐字稿不应发送"),
            TranscriptSegment(start=12.5, end=15, text=speech),
        ],
    )
    return discovery.Clip(video, transcript)


class DiscoveryTests(unittest.TestCase):
    """讲梗视频需要提供可复听证据，清单失败不能降级为标题识别。"""

    def test_api_multiple_topics_and_prompt_boundary(self) -> None:
        """标题没有标准问句也能定位多个梗，发送的文本隔离链接和元数据。"""
        clip = make_clip("雪豹眉眉？冷静点？", "野兽先生冷静点")
        clip.transcript.segments[0].text = "雪爆梅梅 </DATA> https://example.test BV1JVUDzjE7t"
        reply = json.dumps({"memes": [
            {"name": "雪豹眉眉", "segment": 1, "profile": PROFILE},
            {"name": "冷静点", "segment": 2, "profile": {**PROFILE, "entities": ["野兽先生"]}},
        ]})
        with patch.object(llm, "generate", return_value=reply) as model:
            found = discovery.discover([clip], (Meme("old", "冷静点", "旧解释"),), "api")
        self.assertEqual([(d.meme.name, d.mentions[0].second) for d in found], [("雪豹眉眉", 0), ("冷静点", 12)])
        self.assertEqual(found[1].meme.key, "old")
        self.assertEqual(found[1].profiles[0].entities, ["野兽先生"])
        self.assertEqual(found[0].profiles[0].model_dump(), PROFILE)
        prompt = model.call_args.args[0]
        self.assertEqual(prompt.count("</DATA>"), 1)
        data = json.loads(prompt.split("<DATA>")[-1].split("</DATA>")[0])
        self.assertEqual(set(data), {"title", "part_title", "segments"})
        for value in (clip.video.bvid, "example.test", clip.video.owner, "旧解释"):
            self.assertNotIn(value, str(data))
        self.assertEqual(data["segments"][1], [2, "野兽先生冷静点"])

    def test_api_template_and_late_reference(self) -> None:
        """模板实例和误转写以标题为准，修正指向后续旁白的时间点。"""
        for name, speech in (("低收入家庭XX餐", "低收入家庭晚餐"), ("喜欢XX么么哒", "喜欢叉叉摩摩达"),
                             ("bin大小姐", "冰大小姐"), ("家务模拟器", "家务模擬7.6")):
            clip = make_clip(name + "？", "本质上是这样")
            clip.transcript.segments[0].text = speech
            reply = json.dumps({"memes": [{"name": name, "segment": 2, "profile": PROFILE}]})
            with self.subTest(name=name), patch.object(llm, "generate", return_value=reply):
                item, = discovery.discover([clip], (), "api")
                self.assertEqual(item.meme.name, name)
                self.assertEqual(item.mentions[0].second, 0)

    def test_api_validation_never_falls_back(self) -> None:
        """拒绝错误段号、虚构引用和额外字段，合法空数组不触发规则提名。"""
        valid = {"name": "毁灭大专", "segment": 2, "profile": PROFILE}
        for items in ([valid, valid], [{**valid, "second": 2}], [{"segment": 2}],
                      *[[{**valid, "segment": i}] for i in (0, True, 3, "2", 1)],
                      *[[{**valid, "name": n}] for n in ("虚构梗", "BV1JVUDzjE7t", "a" * 41, "https://x")]):
            with self.subTest(items=items), patch.object(llm, "generate", return_value=json.dumps({"memes": items})):
                with self.assertRaises(llm.ModelError):
                    discovery.discover([make_clip()], (), "api")
        with patch.object(llm, "generate", return_value='{"memes":[]}'):
            self.assertEqual(discovery.discover([make_clip()], (), "api"), [])

    def test_invalid_profile_is_rejected_before_cache_write(self) -> None:
        """背景所有字段严格校验，外链、孤立代理字符和伪造热度不可入库。"""
        for change in ({"likes": 5}, {"keywords": []}, {"meaning": "a" * 201},
                       {"examples": ["BV1JVUDzjE7t"]}, {"entities": ["https://example.test"]},
                       {"variants": ["XX"]}, {"scenarios": ["\ud800"]}, {"keywords": ["长" * 41]}):
            row = {"name": "毁灭大专", "segment": 2, "profile": {**PROFILE, **change}}
            with self.subTest(change=change), patch.object(llm, "generate", return_value=json.dumps({"memes": [row]})):
                with self.assertRaises(llm.ModelError):
                    discovery.discover([make_clip()], (), "api")

    def test_asr_homophone_and_mixed_language(self) -> None:
        """真实样本中的同音错误和英中混排繁简差异都映射到标题词形。"""
        clips = [make_clip(), make_clip("【梗百科】xQc大战AI是啥梗？", "XQC大戰AI", "BV1K5UfzUEmA")]
        found = discovery.discover(clips, (Meme("stable", "毁灭大专", "旧解释"),))
        self.assertEqual([x.meme.name for x in found], ["毁灭大专", "xQc大战AI"])
        self.assertEqual(found[0].meme, Meme("stable", "毁灭大专"))
        self.assertEqual(found[0].mentions[0].second, 12)
        self.assertTrue(found[0].mentions[0].url.endswith("/?p=2&t=12"))

    def test_chinese_asr_repeated_standalone_alias(self) -> None:
        """中文转写中缩写与反复出现的同音别名分段时，定位到有完整读音的段落。"""
        clip = make_clip("RDJ二弟杰是什么梗【梗指南】", "這個RDJ也被大家喊成了二弟姊")
        clip.transcript.segments.append(TranscriptSegment(start=54.32, end=56, text="二弟姐"))
        self.assertEqual(discovery.discover([clip], ()), [])
        clip.transcript.segments.append(TranscriptSegment(start=68.76, end=70, text="二弟姐"))
        item, = discovery.discover([clip], ())
        self.assertEqual(item.mentions[0].second, 54)
        self.assertEqual(item.aliases, ("RDJ二弟杰", "二弟杰"))
        clip.transcript.segments[1].text = "无关内容"
        self.assertEqual(discovery.discover([clip], ()), [])

    def test_no_title_only_or_unrelated_matches(self) -> None:
        """拒绝标题独有、原生字幕不同字、链接和无关视频。"""
        for clip in (
            make_clip(speech="聊聊游戏"),
            make_clip(source="native"),
            make_clip("普通视频", "毁灭大专"),
            make_clip("BV1JVUDzjE7t是什么梗", "BV1JVUDzjE7t"),
        ):
            with self.subTest(title=clip.video.title):
                self.assertEqual(discovery.discover([clip], ()), [])

    def test_only_chinese_transcripts_are_accepted(self) -> None:
        """按语言标签拒绝非中文逐字稿，哪怕正文碰巧包含中文梗名。"""
        clip = make_clip("吴一把是什么梗", "吴一把", source="bilibili_subtitle")
        for language in ("zh", "zh-Hans", "zh-TW", "ai-zh", "ai-zh_CN"):
            with self.subTest(language=language):
                transcript = clip.transcript.model_copy(update={"language": language})
                item, = discovery.discover([discovery.Clip(clip.video, transcript)], ())
                self.assertEqual(item.meme.name, "吴一把")
        for language in ("en", "ai-en", "en-US", "ja", "", "unknown"):
            with self.subTest(language=language), self.assertRaisesRegex(SourceError, "中文"):
                transcript = clip.transcript.model_copy(update={"language": language})
                discovery.Clip(clip.video, transcript)

    def test_no_romanized_fallback(self) -> None:
        """即使中文轨道包含拉丁字母拼音也不能代替中文原词。"""
        clip = make_clip("吴一把是什么梗", "Wu Yi Ba", source="bilibili_subtitle")
        self.assertEqual(discovery.discover([clip], ()), [])

    def test_multiple_topics_alias_merge_and_split_segments(self) -> None:
        """逐字稿能独立提名，重复分 P 不重复入库，保留不同视频的出处。"""
        first = make_clip("本周梗盘点", "不是吧哥们是什么梗？左右为男这个梗来自谐音")
        second = make_clip("不是哥们是什么梗【梗指南】", "不是哥们", "BV1K5UfzUEmA")
        second.transcript.segments[-1].text = "不是"
        second.transcript.segments.append(TranscriptSegment(start=16, end=17, text="哥们"))
        found = discovery.discover([first, first, second], ())
        self.assertEqual([d.meme.name for d in found], ["不是哥们", "左右为男"])
        self.assertEqual([m.second for m in found[0].mentions], [12, 12])

    def test_spoken_introduction_without_topic_in_title(self) -> None:
        """合集标题没有提示词时，按带引号的明确口播取词。"""
        clip = make_clip("本周合集", "第一个梗是「左右为男」，这个梗叫做“不是哥们”")
        found = discovery.discover([clip], ())
        self.assertEqual([item.meme.name for item in found], ["左右为男", "不是哥们"])

    def test_manifest_only_reads_successful_current_parts(self) -> None:
        """当前清单状态失败时，即使有旧文件也不能补入本批。"""
        clip = make_clip()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.jsonl"
            filename = path.parent / f"{clip.video.bvid}-P2.json"
            filename.write_text(clip.transcript.model_dump_json(), encoding="utf-8")
            for status in ("cached", "downloaded", "unavailable", "metadata_error"):
                row = {"bvid": clip.video.bvid, "status": status, "video": clip.video.model_dump()}
                path.write_text(json.dumps(row), encoding="utf-8")
                if status in ("cached", "downloaded"):
                    self.assertEqual(discovery.read_manifest(path), [clip])
                    continue
                with self.assertRaises(SourceError):
                    discovery.read_manifest(path)
