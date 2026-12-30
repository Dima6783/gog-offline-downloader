"""Рисует логотип: стрелка вниз в лоток. Нужен Pillow: py tools/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
TOP, BOTTOM = (124, 77, 255), (38, 198, 218)
root = Path(__file__).resolve().parent.parent

gradient = Image.new("RGB", (1, S))
for y in range(S):
    gradient.putpixel((0, y), tuple(round(a + (b - a) * y / S) for a, b in zip(TOP, BOTTOM)))
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((32, 32, S - 32, S - 32), 220, fill=255)
icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
icon.paste(gradient.resize((S, S)), (0, 0), mask)

d = ImageDraw.Draw(icon)
white = (255, 255, 255, 255)
d.rounded_rectangle((447, 200, 577, 500), 40, fill=white)              # древко
d.polygon([(292, 440), (732, 440), (512, 670)], fill=white)            # остриё
d.line([(240, 640), (240, 800), (784, 800), (784, 640)], fill=white, width=100, joint="curve")
for x in (240, 784):                                                    # скруглённые края лотка
    d.ellipse((x - 50, 590, x + 50, 690), fill=white)

icon.resize((256, 256), Image.LANCZOS).save(root / "icon.png")
icon.save(root / "icon.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
