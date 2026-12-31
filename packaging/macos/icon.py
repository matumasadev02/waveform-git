"""Draw the app icon at all resolutions required by iconutil."""
from pathlib import Path
from PIL import Image, ImageDraw

folder = Path("build/Waveform.iconset")
folder.mkdir(parents=True, exist_ok=True)
im = Image.new("RGBA", (1024, 1024))
p = ImageDraw.Draw(im)
p.rounded_rectangle((75, 75, 949, 949), radius=198, fill="#102F3B")
p.rounded_rectangle((95, 95, 929, 929), radius=181, outline="#244959", width=7)
ink = "#A4F6D6"
for x, height in [(237, 126), (352, 306), (467, 500), (582, 224), (697, 102), (812, 55)]:
    p.rounded_rectangle((x-29, 516-height//2, x+29, 516+height//2), radius=29, fill=ink)
p.line([(467, 653), (548, 734), (762, 734)], fill="#FFB76D", width=34, joint="curve")
p.ellipse((701, 673, 823, 795), fill="#FFB76D")
p.ellipse((737, 709, 787, 759), fill="#102F3B")
for size in (16, 32, 128, 256, 512):
    for scale in (1, 2):
        suffix = "@2x" if scale == 2 else ""
        im.resize((size*scale, size*scale), Image.Resampling.LANCZOS).save(
            folder / f"icon_{size}x{size}{suffix}.png")
