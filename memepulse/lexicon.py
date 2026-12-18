"""MemePulse 的中文梗词典与通用筛选词表。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LexiconEntry:
    """一条可复用的梗词条。

    Attributes:
        key: 稳定的词条标识。
        name: 榜单展示的梗名。
        explanation: 一句话使用说明，不确定时留空。
        aliases: 同一梗的完整触发词或常见异写，匹配前会做紧凑归一化。
    """

    key: str
    name: str
    explanation: str
    aliases: tuple[str, ...]


# 只收录能脱离单条热门视频复用的完整句式、谐音或明确玩梗短语。
LEXICON: tuple[LexiconEntry, ...] = (
    LexiconEntry(
        key="qichu-renmen-yiwei",
        name="起初人们以为…",
        explanation="用“起初人们以为……”开头，反衬后来的事完全出乎意料。",
        aliases=("起初人们以为", "起初人们还以为", "起初大家以为"),
    ),
    LexiconEntry(
        key="ni-guan-zhe-jiao",
        name="你管这叫…",
        explanation="用反问吐槽眼前的东西和名字完全不搭。",
        aliases=("你管这叫", "你管这也叫", "你管这个叫"),
    ),
    LexiconEntry(
        key="zuoyou-weinan",
        name="左右为男",
        explanation="“左右为难”的谐音，用来调侃被男性夹在中间、进退两难。",
        aliases=("左右为男",),
    ),
    LexiconEntry(
        key="duidui-zhanshen",
        name="对对子战神",
        explanation="调侃接话总要对仗押韵、像在表演对对子的人。",
        aliases=("对对子战神",),
    ),
    LexiconEntry(
        key="supa-saiyaren",
        name="速趴赛亚人",
        explanation="“超级赛亚人”的戏谑音译，常用来夸张形容变身或气势爆发。",
        aliases=("速趴赛亚人", "速趴赛亚", "速趴塞亚人", "速趴超级赛亚人"),
    ),
    LexiconEntry(
        key="kuqi-maqi",
        name="库奇马齐以给给，嘛咪呗呗烘",
        explanation="",
        aliases=(
            "库奇马齐以给给，嘛咪呗呗烘",
            "库奇马齐以给给",
            "库奇马齐",
            "嘛咪呗呗烘",
        ),
    ),
    LexiconEntry(
        key="bushi-gemen",
        name="不是哥们",
        explanation="用突然的“不是哥们”表达无语、错愕或不敢置信。",
        aliases=("不是哥们", "不是哥们儿", "不是吧哥们"),
    ),
    LexiconEntry(
        key="zundu-jiadu",
        name="尊嘟假嘟",
        explanation="“真的假的”的可爱谐音，用来表示怀疑或惊讶。",
        aliases=("尊嘟假嘟", "真嘟假嘟"),
    ),
    LexiconEntry(
        key="tingjun-yixi",
        name="听君一席话，如听一席话",
        explanation="用来调侃对方说了一通却等于没说。",
        aliases=("听君一席话，如听一席话", "听君一席话，胜听一席话"),
    ),
    LexiconEntry(
        key="wolei-ge",
        name="我嘞个…",
        explanation="用“我嘞个……”起头，表达震惊、无语或感叹。",
        aliases=(
            "我嘞个去",
            "我嘞个豆",
            "我嘞个乖乖",
            "我嘞个天",
            "我勒个去",
            "我勒个豆",
            "我勒个天",
        ),
    ),
)

# 明确属于营销、新闻、影评、活动或仅上热搜现象的通用标题标记。
REJECT_TITLE_MARKERS: tuple[str, ...] = (
    # 营销、预告与课程
    "广告",
    "促销",
    "代言",
    "预约",
    "预售",
    "首曝",
    "预告",
    "新品",
    "优惠",
    "折扣",
    "领券",
    "抽奖",
    "福利",
    "购买",
    "下单",
    "联名",
    "品牌",
    "赞助",
    "推广",
    "发布会",
    "营业",
    "课程",
    "教程",
    "训练营",
    "招生",
    "报名",
    "速成",
    "蒙题",
    "指南",
    "测评",
    "评测",
    "攻略",
    "全收集",
    "一条龙",
    "上线",
    # 活动与新闻事件
    "活动",
    "预警",
    "盛典",
    "大赛",
    "挑战赛",
    "晚会",
    "新闻",
    "快讯",
    "通报",
    "官宣",
    "回应",
    "落幕",
    "开幕",
    "纪录片",
    "专访",
    "访谈",
    "对话",
    "举行",
    "召开",
    "比赛",
    "赛季",
    "公益",
    "线下活动",
    "热搜",
    "热榜",
    "热议",
    "话题",
    "爆火",
    "走红",
    "冲上",
    # 影评、解析与盘点
    "影评",
    "点评",
    "观后感",
    "锐评",
    "吐槽",
    "解析",
    "盘点",
    "拉片",
    "解读",
    "杂谈",
    "播客",
    "合集",
    "实录",
    "回顾",
    "总结",
    "评分",
    "口碑",
)

# 新梗提取只在这些强二创、鬼畜或空耳语境中启用。
NOVEL_CONTEXT_MARKERS: tuple[str, ...] = (
    "鬼畜",
    "空耳",
    "音MAD",
    "二创",
    "整活",
    "玩梗",
)

# 提取新梗短语时排除语境词、作品形态与说明性词语，不罗列具体作品名。
NOVEL_PHRASE_BLOCKLIST: tuple[str, ...] = (
    "鬼畜",
    "空耳",
    "音mad",
    "二创",
    "整活",
    "预告",
    "官方",
    "宣传",
    "主题曲",
    "片尾曲",
    "片头曲",
    "插曲",
    "翻唱",
    "解说",
    "影评",
    "点评",
    "解析",
    "攻略",
    "测评",
    "教程",
    "电影",
    "电视剧",
    "剧集",
    "动画",
    "游戏",
    "纪录片",
    "角色",
    "主角",
    "反派",
    "作品",
    "人物",
    "联动",
    "赛季",
    "番剧",
    "漫画",
    "小说",
    "系列",
    "合集",
    "特辑",
    "花絮",
)

# 通用角色称谓后缀：避免把“某某博士/队长”这类人物名直接当作新梗，
# 不维护具体作品或角色名单。
CHARACTER_ROLE_SUFFIXES: tuple[str, ...] = (
    "博士",
    "教授",
    "队长",
    "先生",
    "小姐",
    "夫人",
    "公主",
    "王子",
    "国王",
    "将军",
    "校长",
    "老师",
    "主任",
    "社长",
    "会长",
    "部长",
    "探长",
    "警长",
    "局长",
    "侠",
)
