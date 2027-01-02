"""Minimalist high-DPI lock icon generator (`assets/airlock.png` & `assets/airlock.ico`)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw

from airlock import config


def build_lock_icon_image(size: int = 512) -> Image.Image:
    """Render a crisp anti-aliased minimalist lock icon onto a dark slate squircle."""
    # Oversample 2x for clean downsampled anti-aliased edges.
    scale = 2
    canvas_size = size * scale
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(canvas_size * 0.06)
    outer = [pad, pad, canvas_size - pad, canvas_size - pad]
    radius = int(canvas_size * 0.22)

    # Dark slate badge background + subtle steel-blue border
    border_w = max(2, int(canvas_size * 0.03))
    draw.rounded_rectangle(
        outer,
        radius=radius,
        fill=(15, 23, 42, 255),       # #0f172a
        outline=(56, 189, 248, 235),  # #38bdf8 cyan-blue accent
        width=border_w,
    )

    # Shackle (upper U-arch)
    cx = canvas_size // 2
    shackle_w = int(canvas_size * 0.34)
    shackle_stroke = max(4, int(canvas_size * 0.075))
    shackle_top = int(canvas_size * 0.20)
    shackle_bottom = int(canvas_size * 0.56)
    shackle_box = [
        cx - shackle_w // 2,
        shackle_top,
        cx + shackle_w // 2,
        shackle_bottom,
    ]
    draw.rounded_rectangle(
        shackle_box,
        radius=shackle_w // 2,
        outline=(226, 232, 240, 255),  # #e2e8f0 crisp light slate
        width=shackle_stroke,
    )

    # Lock body (solid rounded rectangle)
    body_w = int(canvas_size * 0.50)
    body_top = int(canvas_size * 0.44)
    body_bottom = int(canvas_size * 0.79)
    body_radius = int(canvas_size * 0.075)
    body_box = [
        cx - body_w // 2,
        body_top,
        cx + body_w // 2,
        body_bottom,
    ]
    draw.rounded_rectangle(
        body_box,
        radius=body_radius,
        fill=(56, 189, 248, 255),  # #38bdf8
    )

    # Minimalist keyhole cutout in dark slate
    hole_r = int(canvas_size * 0.048)
    hole_cy = int(canvas_size * 0.58)
    draw.ellipse(
        [cx - hole_r, hole_cy - hole_r, cx + hole_r, hole_cy + hole_r],
        fill=(15, 23, 42, 255),
    )
    slot_w = max(4, int(canvas_size * 0.042))
    slot_bottom = int(canvas_size * 0.70)
    draw.rounded_rectangle(
        [cx - slot_w // 2, hole_cy, cx + slot_w // 2, slot_bottom],
        radius=slot_w // 3,
        fill=(15, 23, 42, 255),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def ensure_icon_assets(assets_dir: Optional[Path] = None) -> tuple[Path, Path]:
    """Generate `airlock.png` and multi-resolution `airlock.ico` if missing (or overwrite)."""
    target_dir = assets_dir if assets_dir is not None else config.ASSETS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    png_path = target_dir / "airlock.png"
    ico_path = target_dir / "airlock.ico"

    master = build_lock_icon_image(256)
    master.save(str(png_path), format="PNG")
    master.save(
        str(ico_path),
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path, png_path


if __name__ == "__main__":
    ico, png = ensure_icon_assets()
    print(f"Generated {ico} and {png}")
