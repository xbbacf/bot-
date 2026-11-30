"""风声：群氛围播报（设计文档 §12 模板库）。

只做「呈现」不做「数值」：读的时候随机挑一条，占位符用随机名片号填。
"""
from __future__ import annotations

import random

import aiosqlite

from ..models import Uid, now

TEMPLATES = [
    "有人深夜给 {B} 送去一封没有署名的信。",
    "有人捞到一句话，停了很久，最后又放回了海里。",
    "今晚有三个人在想同一件事。",
    "有人在海边坐了一整夜，什么也没投。",
    "一句话被五个人捞起，只有一个人回了它。",
    "有人把勇气忘在了海边。",
    "某盏灯又亮到了凌晨两点。",
    "有人替一句没说完的话，说完了后半句。",
    "有人许了个愿，被两个人接住了。",
    "有人把一段牵绊留成了余温。",
    "有人在墙上点了一次「我懂」。",
    "一句话漂了三十天，又回到写它的人手里。",
    "有人今天只捞不投。",
    "某段牵绊重新燃了起来。",
    "有人申请了搭档，对方还没看见。",
    "今晚的海很平静，只有十句话说出口。",
    "有人在深夜回了一句话，然后下线。",
    "有人把一句话放回了海里，让它继续漂。",
    "有人第一次投瓶，就捞到了自己。",
    "一段牵绊结束了，但温度还在。",
    "有人给一个陌生人的话点了共鸣。",
    "今晚起雾，所有的话都没有来处。",
    "有人攒够了五条回响。",
    "海里没有人说话，但灯还亮着。",
]


async def _some_uids(db: aiosqlite.Connection, n: int) -> list[str]:
    cur = await db.execute(
        "SELECT uid FROM account ORDER BY RANDOM() LIMIT ?", (n,))
    return [r[0] for r in await cur.fetchall()]


async def whisper(db: aiosqlite.Connection, chance: float = 0.35) -> str | None:
    """掷骰决定这次要不要出风声；出就落库并返回文案。"""
    if random.random() > chance:
        return None
    uids = await _some_uids(db, 3)
    picks = uids + ["某人"] * (3 - len(uids))
    line = random.choice(TEMPLATES).format(A=picks[0], B=picks[1], C=picks[2])
    await db.execute(
        "INSERT INTO rumor(content,scope,at) VALUES(?,'public',?)", (line, now()))
    await db.commit()
    return line
