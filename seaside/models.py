from __future__ import annotations

import typing as t
from dataclasses import dataclass, field
from datetime import datetime, timezone

Uid = t.NewType("Uid", str)      # "#A8F3K"
OpenId = t.NewType("OpenId", str)


def now() -> float:
    return datetime.now(timezone.utc).timestamp()


def today() -> str:
    """限频按服务器本地日期切日（部署在 Asia/Shanghai）。"""
    return datetime.now().date().isoformat()


@dataclass
class Account:
    uid: Uid
    name: str
    bio: str = ""
    title: str = ""
    status: str = "active"      # active/anonymous/lowtide/deleted
    created_at: float = field(default_factory=now)
    last_seen: float = field(default_factory=now)
