# 海边 · 参数表（改数值不改逻辑，对应设计文档 §8.2）
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Params:
    # 每日频次上限（超限静默失败）
    cast_daily: int = 3      # 投瓶
    pick_daily: int = 5      # 捞瓶
    reply_daily: int = 3     # 回一句
    bond_daily: int = 3      # 发起绑定

    # 字数上限
    max_len: int = 50        # 瓶子 / 回音
    name_len: int = 12       # 昵称
    bio_len: int = 30        # 简介

    # 时间参数（秒）
    bond_cooldown: int = 7 * 86400       # 解除冷却
    bond_pending_ttl: int = 7 * 86400    # 申请有效期

    # 翻页条数
    echo_page: int = 5
    bond_page: int = 5

    # 亲密值档位
    tiers: tuple[tuple[int, str], ...] = (
        (1001, "刻进旧事"),
        (601, "莫逆"),
        (301, "知己"),
        (101, "相识"),
        (0, "点头之交"),
    )

    def tier(self, affinity: int) -> str:
        for floor, name in self.tiers:
            if affinity >= floor:
                return name
        return self.tiers[-1][1]


PARAMS = Params()
