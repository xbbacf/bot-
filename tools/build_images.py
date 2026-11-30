"""把《海边》原图压成适合 QQ 消息的小图（在开发机上跑，产物提交到仓库）。

用法：
    python3 tools/build_images.py <原图目录> <输出目录>
原图目录里是 01_主面板海景.png … 22_功能_时间胶囊.png。
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

H_W = (1200, 604)        # 横版：面板顶图 / 卡片底图
SQ = 480                 # 方形：分类封面
STRIP_H = 300            # 菜单封面带高度

# 原图序号 → 输出文件名
NAMES = {
    "01": "main", "02": "bottle_result", "03": "card_base", "04": "bond_card",
    "05": "rel", "06": "bottle", "07": "bond", "08": "map", "09": "warmth",
    "10": "memory", "11": "farewell", "12": "dawn", "13": "night", "14": "deep",
    "15": "beacon", "16": "stars", "17": "cover_wave", "18": "cover_bottle",
    "19": "cover_lighthouse", "20": "cover_moon", "21": "echo", "22": "capsule",
}


def _fit(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    """等比缩放后居中裁切，避免变形。"""
    ratio = max(size[0] / im.width, size[1] / im.height)
    im = im.resize((round(im.width * ratio), round(im.height * ratio)), Image.LANCZOS)
    left = (im.width - size[0]) // 2
    top = (im.height - size[1]) // 2
    return im.crop((left, top, left + size[0], top + size[1]))


def main(src: str, out: str) -> int:
    src_dir, out_dir = Path(src), Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    total = 0
    for path in sorted(src_dir.glob("*.png")):
        key = path.name[:2]
        name = NAMES.get(key)
        if not name:
            continue
        im = Image.open(path).convert("RGB")
        square = key in {"17", "18", "19", "20"}
        if square:
            im = _fit(im, (SQ, SQ))
            # 原图右下角有「文字 AI生成」水印，拼封面带入会把水印重复四次，裁掉底部
            im = im.crop((0, 0, SQ, SQ - 80))
            quality = 82
        else:
            im = _fit(im, H_W)
            quality = 85 if name == "card_base" else 80
        dest = out_dir / f"{name}.jpg"
        im.save(dest, "JPEG", quality=quality, optimize=True, progressive=True)
        total += dest.stat().st_size
        print(f"{dest.name:22} {im.width}x{im.height}  {dest.stat().st_size // 1024} KB")

    # 四张方形封面拼成一条菜单封面带（顺序：海浪 瓶 灯塔 月光）
    covers = [Image.open(out_dir / f"{n}.jpg") for n in
              ("cover_wave", "cover_bottle", "cover_lighthouse", "cover_moon")]
    w = SQ * len(covers)
    strip = Image.new("RGB", (w, covers[0].height), "black")
    for i, c in enumerate(covers):
        strip.paste(c, (i * SQ, 0))
    strip = strip.resize((H_W[0], STRIP_H), Image.LANCZOS)
    dest = out_dir / "menu_strip.jpg"
    strip.save(dest, "JPEG", quality=82, optimize=True, progressive=True)
    total += dest.stat().st_size
    print(f"{dest.name:22} {strip.width}x{strip.height}  {dest.stat().st_size // 1024} KB")
    print(f"合计 {total / 1048576:.2f} MB")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
