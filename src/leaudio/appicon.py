"""The app's icon: headphones on a coloured disc (not the Bluetooth logo,
which is a Bluetooth SIG trademark).

The tray draws it live in a colour per state; shortcuts (Start menu,
desktop, Startup) use `app.ico`, the blue one, next to this file. The .ico
is in git and regenerated if missing; each size is drawn on its own so the
small ones stay sharp.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

ICON_PATH = Path(__file__).with_name("app.ico")
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
COLORS = {
    "streaming": (0, 120, 215),
    "connecting": (225, 150, 0),
    "starting": (225, 150, 0),
    "waiting": (120, 120, 120),
    "stopped": (120, 120, 120),
    "setup": (200, 45, 45),
    "error": (200, 45, 45),
    "off": (60, 60, 70),
    "switching": (225, 150, 0),
    "windows": (110, 80, 170),  # the card is Windows' own Bluetooth now
    "pairing": (0, 150, 120),
}


def icon_image(state: str, size: int = 64) -> Any:
    """Headphones on a coloured disc (Pillow image), drawn at 4x and scaled
    down so the edges are smooth. Coordinates are on a 64 x 64 grid."""
    from PIL import Image, ImageDraw

    big = size * 4
    k = big / 64
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((k, k, big - k, big - k), fill=COLORS.get(state, COLORS["error"]) + (255,))
    white = (255, 255, 255, 255)
    band = 5 if size >= 32 else 6.5  # thicker when small, or it fades out
    draw.arc((16 * k, 16 * k, 48 * k, 48 * k), 180, 360, fill=white, width=round(band * k))
    for left in (12.5, 40.5):  # ear cups, over the ends of the band
        draw.rounded_rectangle((left * k, 31 * k, (left + 11) * k, 48 * k), radius=3.5 * k, fill=white)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def ensure_icon(path: Path = ICON_PATH) -> Path:
    """The .ico for shortcuts, written if it is missing."""
    if not path.is_file():
        images = [icon_image("streaming", size) for size in ICO_SIZES]
        largest = images[-1]
        largest.save(path, format="ICO", sizes=[(s, s) for s in ICO_SIZES], append_images=images[:-1])
    return path
