"""MemePulse 榜单页面状态与说明的离线测试。"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from memepulse import page
from memepulse.models import Board, Candidate, Meme, Mention, Post

UTC = timezone.utc
_OBSERVED_AT = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)


def _candidate(*, confirmed: bool = True) -> Candidate:
    """构造测试用候选词条。

    Args:
        confirmed: 是否属于热梗榜。

    Returns:
        带一条代表原帖的候选对象。
    """
    post = Post(
        bvid="BV1PAGE",
        title="左右为男",
        views=100_000,
        likes=60_000,
        category="生活",
        author_id="author-1",
    )
    return Candidate(
        meme=Meme(key="zuoyou-weinan", name="左右为男", explanation="示例解释"),
        posts=(post,),
        confirmed=confirmed,
    )


class PageRenderTest(unittest.TestCase):
    """验证筛选方式、失败阶段、空态与旧结果保留。"""

    def test_api_success_shows_model_badge_and_explanation(self) -> None:
        """API 成功页应标明模型筛选并说明整批判断、别名归并与词典外上榜。"""
        board = Board(_OBSERVED_AT, (_candidate(),), 12, method="api")

        html = page.render_page(board, now=_OBSERVED_AT + timedelta(hours=1))

        self.assertIn("模型筛选", html)
        self.assertNotIn("规则筛选", html)
        self.assertIn("来源与模型判断", html)
        self.assertIn("整批标题和分区", html)
        self.assertIn("模型判断", html)
        self.assertIn("别名归并", html)
        self.assertIn("词典外", html)
        self.assertIn("50,000", html)
        self.assertIn("2 位不同作者", html)
        self.assertIn("30,000 次播放和 1,000 赞", html)
        self.assertIn("不跨视频累加", html)
        self.assertIn("「待确认」", html)

    def test_rules_success_shows_rules_badge_and_manual_dictionary(self) -> None:
        """规则成功页应继续展示人工词典与待确认说明。"""
        board = Board(_OBSERVED_AT, (_candidate(),), 12)

        html = page.render_page(board, now=_OBSERVED_AT + timedelta(hours=1))

        self.assertIn("规则筛选", html)
        self.assertNotIn("模型筛选", html)
        self.assertIn("来源与词典筛选", html)
        self.assertIn("人工维护的热梗词典", html)
        self.assertIn("词典别名合并", html)
        self.assertNotIn("整批标题和分区", html)
        self.assertIn("50,000", html)
        self.assertIn("「待确认」", html)

    def test_llm_failure_without_history_uses_accurate_empty_state(self) -> None:
        """无历史时模型失败不得误标来源失败，也不得声称规则成功。"""
        failed_at = _OBSERVED_AT + timedelta(hours=1)
        board = Board(
            None,
            (),
            0,
            failed_at,
            method="rules",
            failure_stage="llm",
        )

        html = page.render_page(board, now=failed_at)

        self.assertIn("尚未成功判断", html)
        self.assertIn("最近一次模型判断失败", html)
        self.assertNotIn("最近一次采集失败", html)
        self.assertNotIn("规则筛选", html)
        self.assertNotIn("模型筛选", html)
        self.assertNotIn("来源恢复后再运行一次采集", html)
        self.assertIn("模型判断恢复后再运行一次采集", html)
        self.assertIn("模型暂未生成榜单", html)

    def test_source_failure_keeps_source_message_and_old_result(self) -> None:
        """来源失败保持原文，并保留最近成功结果与过期提示。"""
        failed_at = _OBSERVED_AT + timedelta(hours=1)
        board = Board(
            _OBSERVED_AT,
            (_candidate(),),
            12,
            failed_at,
            method="api",
            failure_stage="source",
        )

        html = page.render_page(board, now=_OBSERVED_AT + timedelta(hours=7))

        self.assertIn("最近一次采集失败", html)
        self.assertNotIn("最近一次模型判断失败", html)
        self.assertIn("当前仍显示最近一次成功结果", html)
        self.assertIn("模型筛选", html)
        self.assertIn("左右为男", html)
        self.assertIn('role="status">数据已过期</span>', html)

    def test_llm_failure_after_success_keeps_old_result_and_stale_hint(self) -> None:
        """成功后的模型失败应提示模型判断失败，同时保留旧榜与过期提示。"""
        failed_at = _OBSERVED_AT + timedelta(hours=1)
        board = Board(
            _OBSERVED_AT,
            (_candidate(),),
            12,
            failed_at,
            method="rules",
            failure_stage="llm",
        )

        html = page.render_page(board, now=_OBSERVED_AT + timedelta(hours=7))

        self.assertIn("最近一次模型判断失败", html)
        self.assertNotIn("最近一次采集失败", html)
        self.assertIn("规则筛选", html)
        self.assertIn("左右为男", html)
        self.assertIn('role="status">数据已过期</span>', html)

    def test_empty_database_does_not_claim_rules_success(self) -> None:
        """从未成功时即使 method 默认 rules，也不显示任何筛选成功标签。"""
        board = Board(None, (), 0)

        html = page.render_page(board, now=_OBSERVED_AT)

        self.assertIn("尚未成功采集", html)
        self.assertNotIn("规则筛选", html)
        self.assertNotIn("模型筛选", html)
        self.assertIn("来源与筛选", html)
        self.assertNotIn("最近一次采集失败", html)
        self.assertNotIn("最近一次模型判断失败", html)

    def test_success_without_candidates_keeps_method_badge(self) -> None:
        """成功但无候选时仍展示成功方式，并使用准确空态。"""
        board = Board(_OBSERVED_AT, (), 12, method="api")

        html = page.render_page(board, now=_OBSERVED_AT + timedelta(hours=1))

        self.assertIn("模型筛选", html)
        self.assertIn("本轮暂无热梗上榜", html)
        self.assertIn("本轮没有待确认的线索", html)

    def test_uploader_note_displays_names(self) -> None:
        """投稿覆盖文案显示 UP 主名字而非 UID。"""
        board = Board(
            _OBSERVED_AT,
            (),
            40,
            source="uploaders",
            source_note="投稿 · 1544008396 20/20 条，94510621 20/20 条",
        )

        html = page.render_page(board, now=_OBSERVED_AT + timedelta(hours=1))

        self.assertIn("投稿 · 梗百科 20/20 条，梗指南 20/20 条", html)
        self.assertNotIn("1544008396", html)
        self.assertNotIn("94510621", html)

    def test_mention_label_omits_first_part_and_zero_time(self) -> None:
        """讲解链接仅显示有信息量的分 P 和命中时间。"""
        post = _candidate().posts[0]
        candidate = Candidate(
            meme=Meme(key="sample", name="示例梗"),
            posts=(post,),
            confirmed=True,
            mentions=(
                Mention("BV1PAGE", "示例讲解", "梗百科", 1, 0),
                Mention("BV1PAGE", "示例讲解", "梗指南", 2, 75),
            ),
        )
        board = Board(_OBSERVED_AT, (candidate,), 1, source="uploaders")

        html = page.render_page(board, now=_OBSERVED_AT + timedelta(hours=1))

        self.assertIn(">讲解 · 梗百科 ↗</a>", html)
        self.assertIn(">讲解 · 梗指南 P2 01:15 ↗</a>", html)
        self.assertNotIn(">讲解 · 梗百科 P1", html)
        self.assertNotIn(">讲解 · 梗百科 00:00", html)
        self.assertIn("BV1PAGE/?p=1&amp;t=0", html)
        self.assertIn("BV1PAGE/?p=2&amp;t=75", html)


if __name__ == "__main__":
    unittest.main()
