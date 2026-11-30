"""图片层：面板顶图（静态文件，走公网 URL）。

QQ 的 markdown 消息里图片必须是**公网可访问的 URL**，平台会自己下载转存，
所以服务器只当图床：`static/seaside/*.jpg` 由 Caddy 挂在 `SEASIDE_STATIC_URL`
下面。没配 URL 就自动降级成纯文字，一条图都不发（本地开发/私有部署默认如此）。

语法是平台特有的：尺寸写在 alt 里 —— `![海边 #900px #453px](url)`。
"""
from __future__ import annotations

import os
from pathlib import Path

STATIC_URL = (os.getenv("SEASIDE_STATIC_URL") or "").rstrip("/")
STATIC_DIR = Path(os.getenv("SEASIDE_STATIC_DIR")
                  or (Path(__file__).resolve().parent.parent / "static"))

# 面板 → 顶图。横版 1200x604，聊天里按 900x453 显示。
PANEL_IMG = {
    "menu": "main",
    "me": "main",
    "bottle": "bottle",
    "rel": "rel",
    "memory": "memory",
    "group": "stars",
    "set": "night",
    "pick": "bottle_result",
    "echo": "echo",
    "capsule": "capsule",
    "warmth": "warmth",
    "map": "map",
    "bond": "bond_card",
    "wall": "beacon",
    "register": "dawn",
    "farewell": "farewell",
    "time": "stars",
    "rite": "dawn",
    "co": "beacon",
    "self": "main",
}


def enabled() -> bool:
    return bool(STATIC_URL)


def banner(key: str, w: int = 900, h: int = 453) -> str:
    """面板顶部配图，返回一行 markdown；没配图床时返回空串。"""
    name = PANEL_IMG.get(key)
    if not STATIC_URL or not name:
        return ""
    return f"![海边 #{w}px #{h}px]({STATIC_URL}/seaside/{name}.jpg)\n"


def gen_url(filename: str) -> str:
    """动态生成的图（名片卡等）也是静态文件，落在 static/gen 下。"""
    return f"{STATIC_URL}/gen/{filename}" if STATIC_URL else ""


def gen_dir() -> Path:
    return STATIC_DIR / "gen"
