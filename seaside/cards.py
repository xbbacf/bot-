"""名片卡：用 PIL 在底图上叠字，生成一张真正的「卡」。

为什么只给名片做动态图：聊天里的文字本来就是矢量渲染、能选中能复制，把文字
烤进 JPEG 只会更糊；只有名片这种「它就是一张卡」的地方，做成图才更值。
其他面板都用干净顶图 + 文字，不改图就能换文案。

渲染有缓存（按内容哈希），失败一律降级成纯文字，绝不影响回复。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from functools import lru_cache
from pathlib import Path

from . import images

try:                                    # 没装 Pillow 也要能跑（降级纯文字）
    from PIL import Image, ImageDraw, ImageFont
    _HAS_PIL = True
except Exception:                       # noqa: BLE001
    _HAS_PIL = False


_CARD_WH = (1200, 604)
_MARGIN = 74
_CACHE_CAP = 800

# (文件, ttc 里的索引) —— 索引 2 是简体中文那一套字形
_FONTS = {
    "regular": ("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc", 2),
    "medium": ("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Medium.ttc", 2),
}

_INK = (245, 243, 238)
_INK_2 = (169, 180, 192)
_INK_3 = (143, 160, 179)
_LINE = (255, 255, 255, 40)


def _font_paths() -> list[tuple[str, int]]:
    env = os.getenv("SEASIDE_CARD_FONT")
    out = []
    if env:
        out.append((env, 2))
    out += list(_FONTS.values())
    out += [
        ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 2),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ]
    return out


@lru_cache(maxsize=32)
def _font(size: int, weight: str = "regular"):
    for path, index in _font_paths():
        if not Path(path).exists():
            continue
        try:
            return ImageFont.truetype(path, size, index=index)
        except Exception:               # noqa: BLE001
            continue
    raise RuntimeError("找不到中文字体，名片卡降级为文字")


def available() -> bool:
    if not _HAS_PIL or not images.enabled():
        return False
    try:
        _font(28)
        return (images.STATIC_DIR / "seaside" / "card_base.jpg").exists()
    except Exception:                   # noqa: BLE001
        return False


def _wrap(draw, text: str, font, width: int) -> list[str]:
    lines, cur = [], ""
    for ch in text:
        if draw.textlength(cur + ch, font=font) <= width:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines[:2]


def _render(data: dict) -> Path:
    """把名片画成一张图，返回文件路径。"""
    base = Image.open(images.STATIC_DIR / "seaside" / "card_base.jpg").convert("RGB")
    im = base.resize(_CARD_WH, Image.LANCZOS)
    draw = ImageDraw.Draw(im, "RGBA")

    # 左侧压一层渐变暗底，保证长简介也读得清
    w, h = _CARD_WH
    for x in range(0, int(w * 0.72), 4):
        alpha = int(150 * (1 - x / (w * 0.72)))
        draw.rectangle([x, 0, x + 4, h], fill=(6, 12, 20, alpha))

    f_name = _font(60, "medium")
    f_uid = _font(30)
    f_bio = _font(30)
    f_line = _font(28)
    f_mood = _font(24)

    y = 96
    draw.text((_MARGIN, y), data["name"], font=f_name, fill=_INK)
    y += 86
    draw.text((_MARGIN, y), data["uid"], font=f_uid, fill=_INK_2)
    y += 58
    draw.line([(_MARGIN, y), (_MARGIN + 430, y)], fill=_LINE, width=2)
    y += 34
    for line in _wrap(draw, f"「{data['bio']}」", f_bio, 560):
        draw.text((_MARGIN, y), line, font=f_bio, fill=(221, 227, 234))
        y += 44
    y += 12
    draw.text((_MARGIN, y), f"风评 · {data['rep']}", font=f_line, fill=_INK_2)
    y += 44
    draw.text((_MARGIN, y),
              f"牵绊 {data['bond']}　余温 {data['warm']}　回响 {data['res']}",
              font=f_line, fill=_INK_2)
    y += 44
    draw.text((_MARGIN, y), f"状态 · {data['status']}", font=f_line, fill=_INK_2)

    draw.text((_MARGIN, h - 74), data["mood"], font=f_mood, fill=_INK_3)
    return _save(im)


def _save(im) -> Path:
    out_dir = images.gen_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"card-{int(time.time())}-{os.getpid()}.jpg"
    tmp = out_dir / name
    im.save(tmp, "JPEG", quality=88, optimize=True)
    _prune(out_dir)
    return tmp


def _prune(out_dir: Path) -> None:
    """缓存别无限长：超过上限就删最旧的一批。"""
    try:
        files = sorted(out_dir.glob("card-*.jpg"), key=lambda p: p.stat().st_mtime)
        for old in files[:-_CACHE_CAP]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def card_url(data: dict) -> str:
    """按内容哈希复用已有卡片，返回可直接塞进 markdown 的 URL。"""
    if not available():
        return ""
    try:
        key = hashlib.sha1(json.dumps(data, ensure_ascii=False, sort_keys=True)
                           .encode("utf-8")).hexdigest()[:16]
        out_dir = images.gen_dir()
        dest = out_dir / f"card-{key}.jpg"
        if not dest.exists():
            produced = _render(data)
            try:
                produced.replace(dest)          # 原子替换，多 worker 也安全
            except OSError:
                if produced.exists():
                    produced.unlink(missing_ok=True)
                if not dest.exists():
                    return ""
            else:
                # 清掉 key 之外的临时图
                for tmp in out_dir.glob("card-*-*.jpg"):
                    tmp.unlink(missing_ok=True)
        return images.gen_url(dest.name)
    except Exception:                           # noqa: BLE001
        return ""


def markdown(data: dict, w: int = 900, h: int = 453) -> str:
    url = card_url(data)
    return f"![名片 #{w}px #{h}px]({url})\n" if url else ""
