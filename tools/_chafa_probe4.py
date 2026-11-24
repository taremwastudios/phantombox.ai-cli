import chafa
from PIL import Image
from pathlib import Path
from rich.text import Text
for name in ["groq","claude_dark","nvidia_dark","openai"]:
 p=Path(f"src/phantombox/providers/{name}.png")
 if not p.exists(): print("missing",name); continue
 im=Image.open(p).convert("RGBA")
 bg=Image.new("RGBA", im.size, (13,17,23,255)); im=Image.alpha_composite(bg, im).convert("RGB")
 cfg=chafa.CanvasConfig(); cfg.width=4; cfg.height=1
 cfg.canvas_mode=chafa.CanvasMode.CHAFA_CANVAS_MODE_TRUECOLOR
 cfg.pixel_mode=chafa.PixelMode.CHAFA_PIXEL_MODE_SYMBOLS
 cfg.color_space=chafa.ColorSpace.CHAFA_COLOR_SPACE_RGB
 cfg.dither_mode=chafa.DitherMode.CHAFA_DITHER_MODE_NONE
 cfg.preprocessing=True
 c=chafa.Canvas(cfg); c.draw_all_pixels(chafa.PixelType.CHAFA_PIXEL_RGB8, im.tobytes(), im.width, im.height, im.width*3)
 raw=c.print(fallback=True).decode('utf-8','replace')
 print(name, repr(Text.from_ansi(raw).plain))
