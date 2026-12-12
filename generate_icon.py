"""Generate minimalist Studio Black & Graphite icons for Clean Sync."""

import math
import os
from PIL import Image, ImageDraw


def create_clean_sync_icon(size: int = 512) -> Image.Image:
    """Render a crisp geometric Studio Black Clean Sync mark at ``size x size``."""
    scale = 4
    hi = size * scale
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(hi * 0.04)
    radius = int(hi * 0.20)
    # Studio Graphite frame + Studio Carbon fill
    draw.rounded_rectangle(
        [pad, pad, hi - pad, hi - pad],
        radius=radius,
        fill=(11, 11, 12, 255),
        outline=(39, 39, 42, 255),
        width=max(4, int(hi * 0.02)),
    )

    cx = hi / 2.0
    cy = hi / 2.0
    ring_r = hi * 0.27
    stroke_w = max(8, int(hi * 0.068))

    bbox = [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r]

    # Top-right sync arc (from -145 deg to -15 deg) in crisp off-white #ededed
    draw.arc(bbox, start=-148, end=-18, fill=(237, 237, 237, 255), width=stroke_w)
    # Bottom-left sync arc (from 35 deg to 165 deg) in crisp off-white #ededed
    draw.arc(bbox, start=32, end=162, fill=(237, 237, 237, 255), width=stroke_w)

    def _arrowhead(angle_deg: float, tangent_dir: int, color: tuple[int, int, int, int]) -> None:
        rad = math.radians(angle_deg)
        tip_r = ring_r
        px = cx + tip_r * math.cos(rad)
        py = cy + tip_r * math.sin(rad)
        # Unit tangent vector in direction of travel
        tx = -math.sin(rad) * tangent_dir
        ty = math.cos(rad) * tangent_dir
        nx = math.cos(rad)
        ny = math.sin(rad)

        head_len = hi * 0.115
        head_half_w = hi * 0.075
        back_x = px - tx * head_len * 0.45
        back_y = py - ty * head_len * 0.45
        tip_x = px + tx * head_len * 0.65
        tip_y = py + ty * head_len * 0.65

        pts = [
            (tip_x, tip_y),
            (back_x + nx * head_half_w, back_y + ny * head_half_w),
            (back_x - nx * head_half_w, back_y - ny * head_half_w),
        ]
        draw.polygon(pts, fill=color)

    # Top arc arrow points clockwise toward -18 deg
    _arrowhead(-18, 1, (237, 237, 237, 255))
    # Bottom arc arrow points clockwise toward 162 deg
    _arrowhead(162, 1, (237, 237, 237, 255))

    # Minimalist dual-destination status core: 2 crisp geometric bars (Local + Cloud) + Safe dot
    dot_r = hi * 0.036
    draw.ellipse(
        [cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r],
        fill=(76, 195, 138, 255),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    root = os.path.dirname(os.path.abspath(__file__))
    assets_dir = os.path.join(root, "assets")
    os.makedirs(assets_dir, exist_ok=True)

    icon = create_clean_sync_icon(512)
    png_path = os.path.join(assets_dir, "clean_sync.png")
    ico_path = os.path.join(assets_dir, "clean_sync.ico")

    icon.save(png_path, format="PNG")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    icon.save(ico_path, format="ICO", sizes=sizes)
    print(f"Generated {png_path} and {ico_path}")


if __name__ == "__main__":
    main()
