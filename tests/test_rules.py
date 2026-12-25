"""MemePulse 梗识别与排序规则的固定样例测试。"""

from __future__ import annotations

import unittest

from memepulse.models import Post
from memepulse.rules import rank_posts


def _post(
    bvid: str,
    title: str,
    *,
    likes: int = 10_000,
    views: int = 100_000,
    category: str = "日常",
    author_id: str = "author-a",
) -> Post:
    """构造测试用热门视频。

    Args:
        bvid: 视频 BV 号。
        title: 视频标题。
        likes: 点赞数。
        views: 播放数。
        category: 视频分区。
        author_id: 作者标识。

    Returns:
        测试用 Post 对象。
    """
    return Post(
        bvid=bvid,
        title=title,
        views=views,
        likes=likes,
        category=category,
        author_id=author_id,
    )


class RankPostsTest(unittest.TestCase):
    """验证普通内容过滤、别名归并与排序规则。"""

    def test_filters_news_ads_events_reviews_and_trick_titles(self) -> None:
        """新闻、广告、活动、影评及仅含“梗”字标题均不应入选。"""
        posts = [
            _post("BV001", "复旦副教授用Excel列公式编数据，公式忘删了，上传官网了！"),
            _post("BV002", "《洛克王国：世界》S6赛季「共绘祈愿」PV首曝，12月31日一起梦回童年！"),
            _post("BV003", "《复联5》无剧透点评！哈哈！"),
            _post("BV004", "烂梗学生与心理老师当众互扇 谁急了？谁错了？"),
            _post("BV005", "你管这叫优惠？速趴赛亚人广告来了"),
            _post("BV006", "某事件冲上热榜，官方回应"),
            _post("BV007", "起初人们以为只是普通降温，气象台发布寒潮预警"),
            _post("BV008", "不是哥们？某品牌新品发布会现场回顾"),
            _post("BV009", "我嘞个去！某地文旅活动开启，现场人山人海"),
            _post("BV010", "尊嘟假嘟？官方回应网传消息"),
        ]

        self.assertEqual(rank_posts(posts), [])

    def test_does_not_treat_movie_characters_as_memes(self) -> None:
        """角色名与影评二创即使跨作者、高赞也不能被识别成梗。"""
        posts = [
            _post(
                "BV101",
                "毁灭博士，为什么你要骗我！！！【复联5搞笑二创】",
                likes=120_000,
                category="鬼畜剧场",
                author_id="author-a",
            ),
            _post(
                "BV102",
                "鬼畜剧场 毁灭博士 笑死",
                likes=88_000,
                category="鬼畜调教",
                author_id="author-b",
            ),
        ]

        self.assertEqual(rank_posts(posts), [])

    def test_merges_aliases_and_normalizes_variants(self) -> None:
        """同一梗的不同写法应合并为一个词条。"""
        posts = [
            _post("BV201", "起初人们还以为只是一场普通的雪", likes=70_000, author_id="a1"),
            _post("BV202", "《起初人们以为…》大结局", likes=60_000, author_id="a2"),
            _post("BV203", "速趴赛亚人", likes=30_000, author_id="a3"),
            _post("BV204", "这 才 是 速 趴 塞 亚 人", likes=20_000, author_id="a4"),
            _post("BV210", "这才是速趴赛亚", likes=15_000, author_id="a10"),
            _post("BV205", "库奇马齐以给给，嘛咪呗呗烘", likes=20_000, author_id="a5"),
            _post("BV206", "库奇马齐 鬼畜", likes=10_000, category="鬼畜调教", author_id="a6"),
            _post("BV207", "嘛咪呗呗烘", likes=8_000, author_id="a7"),
            _post("BV208", "我勒个豆", likes=9_000, author_id="a8"),
            _post("BV209", "我嘞个去", likes=7_000, author_id="a9"),
        ]

        candidates = rank_posts(posts)
        by_name = {candidate.meme.name: candidate for candidate in candidates}

        self.assertEqual(
            [post.bvid for post in by_name["起初人们以为…"].posts],
            ["BV201", "BV202"],
        )
        self.assertEqual(
            [post.bvid for post in by_name["速趴赛亚人"].posts],
            ["BV203", "BV204", "BV210"],
        )
        self.assertEqual(
            [post.bvid for post in by_name["库奇马齐以给给，嘛咪呗呗烘"].posts],
            ["BV205", "BV206", "BV207"],
        )
        self.assertEqual(
            [post.bvid for post in by_name["我嘞个…"].posts],
            ["BV208", "BV209"],
        )

    def test_reusable_phrases_and_unseen_variants(self) -> None:
        """新增经典句式应能命中未见过的常见写法。"""
        posts = [
            _post("BV221", "不是哥们儿，这也行", likes=60_000, author_id="a1"),
            _post("BV222", "真嘟假嘟", likes=60_000, author_id="a2"),
            _post("BV223", "听君一席话，胜听一席话", likes=60_000, author_id="a3"),
            _post("BV224", "我勒个天", likes=60_000, author_id="a4"),
        ]

        candidates = rank_posts(posts)
        by_key = {candidate.meme.key: candidate for candidate in candidates}

        self.assertEqual(
            set(by_key),
            {"bushi-gemen", "zundu-jiadu", "tingjun-yixi", "wolei-ge"},
        )
        self.assertTrue(all(candidate.confirmed for candidate in candidates))

    def test_merges_subject_guan_zhe_jiao_questions(self) -> None:
        """地区/你们等主语加“管这叫……”并带问号时，与“你管这叫”归并。"""
        posts = [
            _post("BV231", "你管这叫观赏鱼???", likes=60_000, author_id="a1"),
            _post("BV232", "哈尔滨管这叫一根冰糖葫芦？？？", likes=50_000, author_id="a2"),
            _post("BV233", "杭州管这叫一根冰糖葫芦？", likes=40_000, author_id="a3"),
            _post("BV234", "你们管这叫正常操作？", likes=30_000, author_id="a4"),
            _post("BV235", "哈尔滨管这叫一根冰糖葫芦。", likes=70_000, author_id="a5"),
            _post("BV236", "当地人管这叫冰糖葫芦", likes=80_000, author_id="a6"),
        ]

        candidates = rank_posts(posts)
        by_key = {candidate.meme.key: candidate for candidate in candidates}

        self.assertEqual(set(by_key), {"ni-guan-zhe-jiao"})
        self.assertEqual(
            [post.bvid for post in by_key["ni-guan-zhe-jiao"].posts],
            ["BV231", "BV232", "BV233", "BV234"],
        )

    def test_confirmation_requires_explicit_lexicon_and_signal(self) -> None:
        """明确词典命中后，单条高赞可上榜，多人传播须排除同一作者和空作者。"""
        posts = [
            _post("BV301", "你管这叫观赏鱼???", likes=50_000, author_id="a1"),
            _post("BV302", "左右为男", likes=49_999, author_id="a2"),
            _post("BV303", "对对子战神 第一集", likes=10_000, author_id="a3"),
            _post("BV304", "对对子战神 第二集", likes=9_000, author_id="a4"),
            _post("BV305", "速趴赛亚人", likes=20_000, author_id="a5"),
            _post("BV306", "速趴赛亚人 二创", likes=19_000, author_id="a5"),
            _post("BV307", "起初人们以为很好笑", likes=18_000, author_id="  "),
            _post("BV308", "起初人们以为要结束了", likes=17_000, author_id=""),
        ]

        candidates = rank_posts(posts)
        by_key = {candidate.meme.key: candidate for candidate in candidates}

        self.assertTrue(by_key["ni-guan-zhe-jiao"].confirmed)
        self.assertFalse(by_key["zuoyou-weinan"].confirmed)
        self.assertTrue(by_key["duidui-zhanshen"].confirmed)
        self.assertFalse(by_key["supa-saiyaren"].confirmed)
        self.assertFalse(by_key["qichu-renmen-yiwei"].confirmed)

    def test_multiple_authors_require_both_signals_on_representative(self) -> None:
        """多人传播的播放和点赞均须由同一条代表视频达标，不能跨视频拼凑。"""
        for views, likes, expected in (
            (30_000, 1_000, True),
            (29_999, 1_000, False),
            (30_000, 999, False),
        ):
            with self.subTest(views=views, likes=likes):
                posts = [
                    _post("BV311", "对对子战神 第一集", views=80_000, likes=900, author_id="a1"),
                    _post("BV312", "对对子战神 第二集", views=views, likes=likes, author_id="a2"),
                ]
                candidate, = rank_posts(posts)
                self.assertEqual(candidate.posts[0], posts[1])
                self.assertEqual(candidate.confirmed, expected)

    def test_deduplicates_bvid_and_assigns_one_meme_per_video(self) -> None:
        """重复 BVID 只保留首次出现，一个视频只归入一个梗。"""
        posts = [
            _post("BV401", "起初人们以为左右为男", likes=60_000, author_id="a1"),
            _post("BV401", "左右为男", likes=99_000, author_id="a2"),
            _post("BV402", "左右为男", likes=40_000, author_id="a3"),
            _post("   ", "你管这叫空白BV", likes=100_000, author_id="a4"),
        ]

        candidates = rank_posts(posts)

        self.assertEqual(len(candidates), 2)
        first = candidates[0]
        self.assertEqual(first.meme.key, "qichu-renmen-yiwei")
        self.assertEqual([post.bvid for post in first.posts], ["BV401"])
        self.assertEqual(first.posts[0].likes, 60_000)

    def test_sorting_uses_layer_then_representative_without_summing(self) -> None:
        """排序先确认后待确认，再比代表视频点赞而非组内累加。"""
        posts = [
            _post("BV501", "起初人们以为A", likes=60_000, views=100_000, author_id="a1"),
            _post("BV502", "起初人们以为B", likes=49_000, views=90_000, author_id="a2"),
            _post("BV503", "你管这叫A", likes=80_000, views=200_000, author_id="a3"),
            _post("BV504", "对对子战神A", likes=12_000, views=300_000, author_id="a4"),
            _post("BV505", "对对子战神B", likes=11_000, views=250_000, author_id="a4"),
            _post("BV506", "左右为男高播放", likes=70_000, views=900_000, author_id="a6"),
            _post("BV507", "速趴赛亚人高赞", likes=70_000, views=500_000, author_id="a7"),
            _post("BV508", "库奇马齐以给给", likes=10_000, author_id="a8"),
        ]

        candidates = rank_posts(posts)
        keys = [candidate.meme.key for candidate in candidates]

        # 待确认的对对子战神即使累计 2.3 万赞，也不能排在确认词条之前。
        self.assertEqual(
            keys,
            [
                "ni-guan-zhe-jiao",
                "zuoyou-weinan",
                "supa-saiyaren",
                "qichu-renmen-yiwei",
                "duidui-zhanshen",
                "kuqi-maqi",
            ],
        )
        self.assertTrue(all(candidate.confirmed for candidate in candidates[:4]))
        self.assertTrue(candidates[3].confirmed)
        self.assertEqual(
            [post.bvid for post in candidates[3].posts],
            ["BV501", "BV502"],
        )
        self.assertFalse(candidates[4].confirmed)

    def test_representative_likes_beat_sum_when_same_layer(self) -> None:
        """同层比较代表视频点赞，不把组内多条低赞相加。"""
        posts = [
            _post("BV601", "起初人们以为 主视频", likes=100_000, author_id="a1"),
            _post("BV602", "起初人们以为 副视频一", likes=90_000, author_id="a2"),
            _post("BV603", "起初人们以为 副视频二", likes=80_000, author_id="a3"),
            _post("BV604", "你管这叫 主视频", likes=110_000, author_id="a4"),
        ]

        candidates = rank_posts(posts)

        self.assertEqual(candidates[0].meme.key, "ni-guan-zhe-jiao")
        self.assertEqual(candidates[1].meme.key, "qichu-renmen-yiwei")

    def test_novel_phrase_requires_strong_context_and_stays_pending(self) -> None:
        """鬼畜或空耳语境中的新短语进入待确认，普通标题不提取。"""
        posts = [
            _post(
                "BV701",
                "鬼畜剧场丨「班味突袭」",
                likes=90_000,
                category="鬼畜剧场",
                author_id="a1",
            ),
            _post(
                "BV702",
                "鬼畜调教 空耳《提瓦特摇摆》",
                likes=80_000,
                category="鬼畜调教",
                author_id="a2",
            ),
            _post(
                "BV703",
                "「普通日常短语」",
                likes=100_000,
                category="日常",
                author_id="a3",
            ),
            _post(
                "BV704",
                "鬼畜剧场「毁灭博士」",
                likes=100_000,
                category="鬼畜剧场",
                author_id="a4",
            ),
            _post(
                "BV705",
                "鬼畜调教 空耳「电子木鱼」",
                likes=70_000,
                category="鬼畜调教",
                author_id="a5",
            ),
        ]

        candidates = rank_posts(posts)
        by_name = {candidate.meme.name: candidate for candidate in candidates}

        # 书名号内《作品名》与作品形态短语应被排除，只留下带引用短语。
        self.assertEqual(set(by_name), {"班味突袭", "电子木鱼"})
        self.assertFalse(by_name["班味突袭"].confirmed)
        self.assertEqual(by_name["班味突袭"].meme.explanation, "")
        self.assertFalse(by_name["电子木鱼"].confirmed)
        self.assertEqual(by_name["电子木鱼"].meme.explanation, "")

    def test_excludes_book_title_and_work_shape_from_novel_extraction(self) -> None:
        """书名号、剧集、角色、作品名等作品形态不能被提取为新梗。"""
        posts = [
            _post(
                "BV711",
                "鬼畜调教 空耳《提瓦特摇摆》",
                likes=90_000,
                category="鬼畜调教",
                author_id="a1",
            ),
            _post(
                "BV712",
                "鬼畜剧场丨「毁灭博士角色」",
                likes=90_000,
                category="鬼畜剧场",
                author_id="a2",
            ),
            _post(
                "BV713",
                "二创「电影名场面」",
                likes=80_000,
                category="鬼畜剧场",
                author_id="a3",
            ),
            _post(
                "BV714",
                "整活「某某剧集」",
                likes=70_000,
                category="鬼畜调教",
                author_id="a4",
            ),
        ]

        self.assertEqual(rank_posts(posts), [])

    def test_novel_phrase_does_not_confirm_even_with_high_signal(self) -> None:
        """未进明确词典的提取短语即使高赞且跨作者也只能待确认。"""
        posts = [
            _post(
                "BV801",
                "鬼畜剧场丨「电子榨菜」",
                likes=200_000,
                category="鬼畜剧场",
                author_id="a1",
            ),
            _post(
                "BV802",
                "鬼畜调教丨「电子榨菜」",
                likes=180_000,
                category="鬼畜调教",
                author_id="a2",
            ),
        ]

        candidates = rank_posts(posts)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].meme.name, "电子榨菜")
        self.assertFalse(candidates[0].confirmed)
        self.assertEqual(len(candidates[0].posts), 2)

    def test_explicit_memes_have_natural_explanations(self) -> None:
        """明确词典命中的词条应带一句自然中文解释。"""
        posts = [
            _post("BV901", "你管这叫观赏鱼???", likes=100_000),
            _post("BV902", "左右为男", likes=20_000),
        ]

        candidates = rank_posts(posts)

        self.assertTrue(all(candidate.meme.explanation for candidate in candidates))
        self.assertIn("反问", candidates[0].meme.explanation)

    def test_unknown_explanation_remains_empty(self) -> None:
        """无法证实的词条解释保持为空，不编造出处。"""
        posts = [
            _post("BV911", "库奇马齐以给给，嘛咪呗呗烘", likes=80_000, author_id="a1"),
            _post("BV912", "鬼畜剧场丨「班味突袭」", likes=60_000, category="鬼畜剧场", author_id="a2"),
        ]

        candidates = rank_posts(posts)
        by_key = {candidate.meme.key: candidate for candidate in candidates}

        self.assertEqual(by_key["kuqi-maqi"].meme.explanation, "")
        self.assertEqual(by_key["auto:班味突袭"].meme.explanation, "")


if __name__ == "__main__":
    unittest.main()
