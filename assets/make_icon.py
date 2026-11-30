"""Generate the LectMate application icon.

Run from the repository root:

    .venv\\Scripts\\python.exe assets\\make_icon.py

The 1024 px master uses a dark rounded-square tile with amber waveform bars and
a teal centre bar.  Every smaller size is re-rendered with supersampling so the
bars stay crisp; no text or fine detail is used, which keeps the mark readable
at 16 px.
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

MASTER_SIZE = 1024
PNG_SIZE = 512
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

ASSETS_DIR = Path(__file__).resolve().parent
ICO_PATH = ASSETS_DIR / "lectmate.ico"
PNG_PATH = ASSETS_DIR / "lectmate.png"
MASTER_PATH = ASSETS_DIR / "lectmate_1024.png"

BACKGROUND_TOP = (22, 30, 42)
BACKGROUND_BOTTOM = (8, 11, 16)
BORDER = (58, 72, 92, 190)
AMBER = (255, 176, 32)
TEAL = (53, 208, 186)

SUPERSAMPLE = 4


def _rounded_tile(dim: int) -> Image.Image:
    """Dark vertical-gradient rounded square with a subtle border."""
    gradient = Image.new("RGBA", (1, dim))
    pixels = gradient.load()
    for y in range(dim):
        t = y / max(dim - 1, 1)
        pixels[0, y] = (
            round(BACKGROUND_TOP[0] * (1 - t) + BACKGROUND_BOTTOM[0] * t),
            round(BACKGROUND_TOP[1] * (1 - t) + BACKGROUND_BOTTOM[1] * t),
            round(BACKGROUND_TOP[2] * (1 - t) + BACKGROUND_BOTTOM[2] * t),
            255,
        )
    gradient = gradient.resize((dim, dim), Image.Resampling.BILINEAR)

    mask = Image.new("L", (dim, dim), 0)
    draw = ImageDraw.Draw(mask)
    margin = round(dim * 0.024)
    radius = round(dim * 0.225)
    draw.rounded_rectangle(
        (margin, margin, dim - margin - 1, dim - margin - 1),
        radius=radius,
        fill=255,
    )
    tile = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
    tile.paste(gradient, (0, 0), mask)

    border = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
    border_draw = ImageDraw.Draw(border)
    border_draw.rounded_rectangle(
        (margin, margin, dim - margin - 1, dim - margin - 1),
        radius=radius,
        outline=BORDER,
        width=max(round(dim * 0.006), 2),
    )
    tile.alpha_composite(border)
    return tile


def _bar(draw: ImageDraw.ImageDraw, cx: float, cy: float, width: float, height: float,
         colour: tuple[int, int, int]) -> None:
    radius = width / 2
    draw.rounded_rectangle(
        (cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2),
        radius=radius,
        fill=colour + (255,),
    )


def render(size: int) -> Image.Image:
    """Render one icon frame at *size* px using supersampling."""
    dim = size * SUPERSAMPLE
    tile = _rounded_tile(dim)

    # Soft warm glow behind the waveform; disappears at small sizes but adds
    # depth to the 1024 px master and PNG export.
    glow = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse(
        (dim * 0.18, dim * 0.22, dim * 0.82, dim * 0.78),
        fill=(255, 176, 32, 34),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=dim * 0.08))
    tile.alpha_composite(glow)

    # Five pill bars form a symmetric audio waveform.  Three bars are used at
    # 16/24 px so each bar remains at least two pixels wide after sampling.
    count = 3 if size <= 24 else 5
    heights = [0.30, 0.55, 0.78, 0.55, 0.30] if count == 5 else [0.36, 0.76, 0.36]
    colours = [AMBER, AMBER, TEAL, AMBER, AMBER] if count == 5 else [AMBER, TEAL, AMBER]

    bar_width = dim * (0.132 if count == 5 else 0.185)
    gap = dim * (0.046 if count == 5 else 0.095)
    total = count * bar_width + (count - 1) * gap
    centre_y = dim * 0.5
    draw = ImageDraw.Draw(tile)
    for index in range(count):
        left = (dim - total) / 2 + index * (bar_width + gap)
        cx = left + bar_width / 2
        height = dim * heights[index]
        _bar(draw, cx, centre_y, bar_width, height, colours[index])

    return tile.resize((size, size), Image.Resampling.LANCZOS)


def _write_ico(path: Path, frames: list[Image.Image]) -> None:
    """Write a multi-size ICO where each frame is a native PNG render.

    Pillow's ICO writer always downsamples one image, which blurs 16 px.  The
    frames here are rendered independently (three bars at 16/24 px).
    """
    payloads: list[bytes] = []
    for frame in frames:
        buffer = io.BytesIO()
        frame.save(buffer, format="PNG")
        payloads.append(buffer.getvalue())

    header_size = 6 + 16 * len(frames)
    offset = header_size
    entries = bytearray()
    for frame, payload in zip(frames, payloads):
        width, height = frame.size
        entries += struct.pack(
            "<BBBBHHII",
            0 if width >= 256 else width,
            0 if height >= 256 else height,
            0,  # colour count (0 = truecolour)
            0,  # reserved
            1,  # colour planes
            32,  # bits per pixel
            len(payload),
            offset,
        )
        offset += len(payload)

    with path.open("wb") as handle:
        handle.write(struct.pack("<HHH", 0, 1, len(frames)))
        handle.write(entries)
        for payload in payloads:
            handle.write(payload)


def main() -> None:
    master = render(MASTER_SIZE)
    master.save(MASTER_PATH)
    master.resize((PNG_SIZE, PNG_SIZE), Image.Resampling.LANCZOS).save(PNG_PATH)
    frames = [render(size) for size, _ in ICO_SIZES]
    _write_ico(ICO_PATH, frames)
    print(f"wrote {MASTER_PATH.name} ({MASTER_SIZE}px)")
    print(f"wrote {PNG_PATH.name} ({PNG_SIZE}px)")
    print(f"wrote {ICO_PATH.name} with sizes: "
          + ", ".join(f"{w}x{h}" for w, h in ICO_SIZES))


if __name__ == "__main__":
    main()
