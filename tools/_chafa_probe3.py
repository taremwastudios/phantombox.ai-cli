import chafa
from PIL import Image
from pathlib import Path
from rich.text import Text
p=Path("src/phantombox/providers/groq.png")
im=Image.open(p).convert("RGBA")
for h in (1,2):
 cfg=chafa.CanvasConfig(); cfg.width=4; cfg.height=h
 cfg.canvas_mode=chafa.CanvasMode.CHAFA_CANVAS_MODE_TRUECOLOR
 cfg.pixel_mode=chafa.PixelMode.CHAFA_PIXEL_MODE_SYMBOLS
 cfg.color_space=chafa.ColorSpace.CHAFA_COLOR_SPACE_RGB
 cfg.dither_mode=chafa.DitherMode.CHAFA_DITHER_MODE_NONE
 c=chafa.Canvas(cfg); c.draw_all_pixels(chafa.PixelType.CHAFA_PIXEL_RGBA8_UNASSOCIATED, im.tobytes(), im.width, im.height, im.width*4)
 raw=c.print(fallback=True).decode('utf-8','replace')
 t=Text.from_ansi(raw); print("h",h,repr(t.plain)); print(t.markup)
