"""做網址預覽圖（貼到聊天室時顯示的圖）→ web/og.jpg（1200x630）

    server/.venv/Scripts/python -m pip install imageio-ffmpeg
    server/.venv/Scripts/python tools/make_og.py

底圖：media-src/door.mp4 的最後一格，原作 緣流 Enru https://x.com/enruzero/status/2030224185755320751
字：media-src/zhizhi.mp4 的「吱什麼吱」。第 9、10 格只差有沒有字，相減就能摳下來
"""
import io
import subprocess
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "media-src"
W, H = 1200, 630                   # 各平台通用的 1.91:1
CROP = (245, 180, 1245, 705)       # 底圖（1280x720）取哪一塊，Yuzumi 在正中間
TEXT_W, TEXT_Y = 600, 548          # 字的寬度、中心高度


def frame(name: str, *pick: str) -> Image.Image:
    png = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *pick[:2],
                          "-i", str(SRC / name), *pick[2:], "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                         check=True, capture_output=True).stdout
    return Image.open(io.BytesIO(png)).convert("RGB")


def nth(name: str, n: int) -> Image.Image:
    return frame(name, "-ss", "0", "-vf", f"select=eq(n\\,{n - 1})")


def cut_text() -> Image.Image:
    """透明背景的「吱什麼吱」。"""
    box = (100, 1000, 1000, 1320)
    plain, text = nth("zhizhi.mp4", 9).crop(box), nth("zhizhi.mp4", 10).crop(box)
    r, g, b = ImageChops.difference(plain, text).split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > 40 else 0)
    mask = mask.filter(ImageFilter.MedianFilter(5))
    # 從外面灌滿，灌不到的就是字（白色筆畫和後面的肚子顏色太近，相減會漏掉）
    outside = mask.copy()
    ImageDraw.floodfill(outside, (0, 0), 128)
    mask = outside.point(lambda v: 0 if v == 128 else 255).filter(ImageFilter.GaussianBlur(1.2))
    text.putalpha(mask)
    return text.crop(mask.point(lambda v: 255 if v > 128 else 0).getbbox())


og = frame("door.mp4", "-sseof", "-0.5").crop(CROP).resize((W, H), Image.LANCZOS)
words = cut_text()
words = words.resize((TEXT_W, round(words.height * TEXT_W / words.width)), Image.LANCZOS)
og.paste(words, ((W - TEXT_W) // 2, TEXT_Y - words.height // 2), words)
out = ROOT / "web" / "og.jpg"
og.save(out, "JPEG", quality=88, optimize=True)
print(out, out.stat().st_size // 1024, "KB")
