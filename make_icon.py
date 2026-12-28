"""Generate assets/app.ico (only needed when rebuilding the icon)."""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).parent / "assets" / "app.ico"
OUT.parent.mkdir(parents=True, exist_ok=True)

size = 256
img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, 248, 248), radius=52, fill=(37, 99, 235, 255))
# Magnifying glass
d.ellipse((54, 52, 164, 162), outline=(255, 255, 255, 255), width=20)
d.line((150, 148, 208, 206), fill=(255, 255, 255, 255), width=24)
# Up arrow inside the lens
d.line((109, 130, 109, 82), fill=(134, 239, 172, 255), width=16)
d.polygon([(109, 70), (86, 96), (132, 96)], fill=(134, 239, 172, 255))
img.save(OUT, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(f"Wrote {OUT}")
