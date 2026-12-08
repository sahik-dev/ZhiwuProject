"""把 icon/ 裡的 rat_jam 影片轉成左上角標題用的會動 GIF（去白底、保留眼白）：

    server/.venv/Scripts/python -m pip install imageio-ffmpeg   # 自帶 ffmpeg，不用另外安裝
    server/.venv/Scripts/python tools/make_logo_gif.py
    server/.venv/Scripts/python tools/make_logo_gif.py icon/其他影片.mp4

輸出：web/logo.gif（64×64，網頁上顯示 32px）

去背：從畫面四邊接近白色的像素開始 flood fill，連到的白色區域才算背景，
被黑色輪廓包住的眼白不會被填到。眼睛被畫面邊緣切到時，眼白也會碰到邊，
所以碰到邊的白色區域要「夠大」或「碰到角落 / 底邊」才當背景。
GIF 的透明只有全透或不透明，半透明的邊緣先和側欄底色混好，才不會有白邊。
"""
import subprocess
import sys
import tempfile
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "icon" / "Pitowo2-2077462628583268804-1.mp4"
OUT = ROOT / "web" / "logo.gif"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

SIZE = 64                 # CSS 32px 的 2 倍
PANEL = (0x27, 0x17, 0x0a)  # style.css 的 --panel（側欄底色）
THRESH = 60               # 和白色差多少以內算白
BIG = 2000                # 碰到邊的白色區域超過這麼多像素（400×400 時）就是背景
FPS = 10


def is_white(c) -> bool:
    return min(c) >= 255 - THRESH


def background_mask(im: Image.Image) -> Image.Image:
    """回傳 L 模式遮罩：255 = 背景。"""
    w, h = im.size
    work = im.copy()
    px = work.load()
    corners = {(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)}
    border = ([(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)]
              + [(0, y) for y in range(h)] + [(w - 1, y) for y in range(h)])
    regions = []   # (標記色, 是否碰到角落或底邊)
    for p in border:
        if not is_white(px[p]):
            continue   # 不是白的，或已經被前面的區域填過（標記色不是白的）
        n = len(regions) + 1
        mark = (1, n // 256, n % 256)
        ImageDraw.floodfill(work, p, mark, thresh=THRESH)
        regions.append(mark)
    sizes = {c: k for k, c in work.getcolors(w * h) if c[0] == 1}

    mask = Image.new("L", (w, h), 0)
    for mark in regions:
        # 這個區域的遮罩：三個通道都等於標記色
        bands = [b.point(lambda v, t=t: 255 if v == t else 0) for b, t in zip(work.split(), mark)]
        region = ImageChops.multiply(ImageChops.multiply(bands[0], bands[1]), bands[2])
        bbox = region.getbbox()
        if not bbox:
            continue
        touches_corner = any(region.getpixel(c) for c in corners)
        touches_bottom = bbox[3] == h
        if sizes.get(mark, 0) >= BIG or touches_corner or touches_bottom:
            mask = ImageChops.lighter(mask, region)
    return mask


def matte(im: Image.Image, mask: Image.Image) -> Image.Image:
    """背景旁邊 2px 內的抗鋸齒像素：把裡面混到的白色換成側欄底色。"""
    ring = ImageChops.subtract(mask.filter(ImageFilter.MaxFilter(5)), mask)
    out = im.copy()
    src, dst, r = im.load(), out.load(), ring.load()
    w, h = im.size
    for y in range(h):
        for x in range(w):
            if r[x, y]:
                c = src[x, y]
                k = min(c) / 255   # 混到多少白
                dst[x, y] = tuple(round(v + k * (p - 255)) for v, p in zip(c, PANEL))
    return out


def frame_to_p(path: Path) -> Image.Image:
    im = Image.open(path).convert("RGB")
    mask = background_mask(im)
    rgba = matte(im, mask).convert("RGBA")
    rgba.putalpha(ImageChops.invert(mask))
    small = rgba.resize((SIZE, SIZE), Image.LANCZOS)
    # 半透明的像素先和底色混好，再切成全透 / 不透明
    flat = Image.alpha_composite(Image.new("RGBA", small.size, PANEL + (255,)), small).convert("RGB")
    clear = small.getchannel("A").point(lambda a: 255 if a < 128 else 0)
    p = flat.quantize(colors=255, dither=Image.Dither.NONE)
    pal = p.getpalette()[:255 * 3]
    pal += [0] * (255 * 3 - len(pal)) + list(PANEL)   # 第 255 色 = 透明
    p.putpalette(pal)
    p.paste(255, mask=clear)
    return p


with tempfile.TemporaryDirectory() as tmp:
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(SRC),
                    str(Path(tmp) / "f%03d.png")], check=True)
    frames = [frame_to_p(p) for p in sorted(Path(tmp).glob("f*.png"))]

frames[0].save(OUT, save_all=True, append_images=frames[1:], duration=1000 // FPS, loop=0,
               disposal=2, transparency=255, optimize=False)
print(f"{SRC.name} -> {OUT.relative_to(ROOT)} ({len(frames)} frames, {OUT.stat().st_size} bytes)")
