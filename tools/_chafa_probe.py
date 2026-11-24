import chafa
from PIL import Image
from pathlib import Path
p=Path("src/phantombox/providers/groq.png")
im=Image.open(p).convert("RGBA")
im.thumbnail((40,40))
cfg=chafa.CanvasConfig()
cfg.width=6; cfg.height=3
cfg.canvas_mode=chafa.CanvasMode.CHAFA_CANVAS_MODE_TRUECOLOR
cfg.pixel_mode=chafa.PixelMode.CHAFA_PIXEL_MODE_SYMBOLS
cfg.color_space=chafa.ColorSpace.CHAFA_COLOR_SPACE_RGB
cfg.dither_mode=chafa.DitherMode.CHAFA_DITHER_MODE_NONE
cfg.fg_color=(255,255,255); cfg.bg_color=(0,0,0)
c=chafa.Canvas(cfg)
data=im.tobytes()
c.draw_all_pixels(chafa.PixelType.CHAFA_PIXEL_RGBA8_UNASSOCIATED, data, im.width, im.height, im.width*4)
out=c.print(fallback=True)
print(type(out), repr(out[:200]))
print(out.decode('utf-8', 'replace'))

