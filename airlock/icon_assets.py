"""Higgsfield-style chamfered neon-lime lock icon generator (`assets/airlock.png` & `assets/airlock.ico`)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw

from airlock import config


def build_lock_icon_image(size: int = 512) -> Image.Image:
    """Render an anti-aliased chamfered tactical dark badge with a `#D9FF00` neon lock icon."""
    scale = 2
    cs = size * scale
    img = Image.new("RGBA", (cs, cs), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(cs * 0.06)
    cut = int(cs * 0.19)
    x1, y1, x2, y2 = pad, pad, cs - pad, cs - pad
    pts = [
        (x1, y1),
        (x2 - cut, y1),
        (x2, y1 + cut),
        (x2, y2),
        (x1 + cut, y2),
        (x1, y2 - cut),
    ]

    # Pure dark OLED badge + crisp #D9FF00 chamfered border
    border_w = max(3, int(cs * 0.032))
    draw.polygon(pts, fill=(10, 10, 13, 255))
    draw.line(pts + [pts[0]], fill=(217, 255, 0, 245), width=border_w, joint="curve")

    # Shackle (upper U-arch)
    cx = cs // 2
    shackle_w = int(cs * 0.32)
    shackle_stroke = max(4, int(cs * 0.074))
    shackle_top = int(cs * 0.21)
    shackle_bottom = int(cs * 0.56)
    draw.rounded_rectangle(
        [cx - shackle_w // 2, shackle_top, cx + shackle_w // 2, shackle_bottom],
        radius=shackle_w // 2,
        outline=(250, 250, 250, 255),
        width=shackle_stroke,
    )

    # Chamfered Lock Body in Neon Acid-Lime (#D9FF00) with 3D bottom bevel (#8EA600)
    body_w = int(cs * 0.48)
    bx1 = cx - body_w // 2
    bx2 = cx + body_w // 2
    by1 = int(cs * 0.44)
    by2 = int(cs * 0.78)
    b_cut = int(cs * 0.075)
    body_pts = [
        (bx1, by1),
        (bx2 - b_cut, by1),
        (bx2, by1 + b_cut),
        (bx2, by2),
        (bx1 + b_cut, by2),
        (bx1, by2 - b_cut),
    ]
    draw.polygon(body_pts, fill=(217, 255, 0, 255))

    # Tactile bottom bevel strip
    bevel_h = max(4, int(cs * 0.045))
    bevel_pts = [
        (bx1, by2 - b_cut - bevel_h // 2),
        (bx1 + b_cut, by2 - bevel_h),
        (bx2, by2 - bevel_h),
        (bx2, by2),
        (bx1 + b_cut, by2),
        (bx1, by2 - b_cut),
    ]
    draw.polygon(bevel_pts, fill=(142, 166, 0, 255))

    # Keyhole cutout
    hole_r = int(cs * 0.046)
    hole_cy = int(cs * 0.57)
    draw.ellipse(
        [cx - hole_r, hole_cy - hole_r, cx + hole_r, hole_cy + hole_r],
        fill=(9, 9, 11, 255),
    )
    slot_w = max(4, int(cs * 0.042))
    slot_bottom = int(cs * 0.69)
    draw.rectangle(
        [cx - slot_w // 2, hole_cy, cx + slot_w // 2, slot_bottom],
        fill=(9, 9, 11, 255),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def ensure_icon_assets(assets_dir: Optional[Path] = None) -> tuple[Path, Path]:
    """Generate `airlock.png` and multi-resolution `airlock.ico`."""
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
