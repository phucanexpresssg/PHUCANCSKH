"""Vẽ ảnh sơ đồ giường gửi khách: giường đã có người tô ĐỎ, giường trống để trắng viền xanh.

Ảnh chỉ có mã giường, không có thông tin khách. Lưu ở data/seatmaps, phục vụ qua /seatmap/<mã>.png.
"""

import secrets
import time

from . import config

DIR = config.ROOT / "data" / "seatmaps"
KEEP_SECONDS = 24 * 3600

GREEN, RED, GREY = (34, 160, 80), (214, 48, 49), (150, 150, 150)
BORDER, TEXT_MUTED = (220, 224, 230), (60, 60, 60)
CELL_W, CELL_H, GAP, PAD, HEAD = 58, 46, 14, 18, 44


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    names = (["arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["arial.ttf", "DejaVuSans.ttf"])
    for n in names + [f"C:/Windows/Fonts/{names[0]}", f"/usr/share/fonts/truetype/dejavu/{names[1]}"]:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_png(seats: list[dict], title: str = "") -> bytes:
    """seats: [{code, pos 'tầng_hàng_cột', free}] -> ảnh PNG."""
    import io

    from PIL import Image, ImageDraw

    floors: dict[int, dict[tuple[int, int], dict]] = {}
    for s in seats:
        try:
            f, r, c = (int(x) for x in s["pos"].split("_"))
        except ValueError:
            continue
        floors.setdefault(f, {})[(r, c)] = s
    if not floors:
        raise ValueError("không có ghế")
    f_head, f_cell, f_title = _font(18), _font(15, bold=True), _font(17, bold=True)
    rows = sorted({r for fl in floors.values() for r, _ in fl})
    cols = sorted({c for fl in floors.values() for _, c in fl})
    cell_w = max(CELL_W, max(int(f_cell.getlength(s["code"])) for s in seats) + 18)
    panel_w = PAD * 2 + len(cols) * cell_w + (len(cols) - 1) * GAP
    panel_h = HEAD + PAD + len(rows) * CELL_H + (len(rows) - 1) * GAP
    top = 50 if title else 12
    legend_h = 44
    W = max(12 + len(floors) * (panel_w + 12), int(f_title.getlength(title)) + 32 if title else 0, 340)
    left = (W - len(floors) * (panel_w + 12) + 12) // 2
    H = top + panel_h + legend_h + 12
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    if title:
        d.text((W / 2, 26), title, fill=TEXT_MUTED, font=f_title, anchor="mm")
    for i, (fno, cells) in enumerate(sorted(floors.items())):
        x0 = left + i * (panel_w + 12)
        d.rounded_rectangle([x0, top, x0 + panel_w, top + panel_h], radius=12, outline=BORDER, width=2)
        d.text((x0 + panel_w - PAD, top + 22), f"Tầng {fno}", fill=TEXT_MUTED, font=f_head, anchor="rm")
        for (r, c), s in cells.items():
            cx = x0 + PAD + cols.index(c) * (cell_w + GAP)
            cy = top + HEAD + rows.index(r) * (CELL_H + GAP)
            box = [cx, cy, cx + cell_w, cy + CELL_H]
            if s["free"]:
                d.rounded_rectangle(box, radius=8, fill="white", outline=GREEN, width=2)
                color = TEXT_MUTED
            else:
                d.rounded_rectangle(box, radius=8, fill=RED, outline=RED, width=2)
                color = "white"
            d.text((cx + cell_w / 2, cy + CELL_H / 2), s["code"], fill=color, font=f_cell, anchor="mm")
    # chú thích
    ly = top + panel_h + 14
    d.rounded_rectangle([14, ly, 40, ly + 20], radius=5, fill="white", outline=GREEN, width=2)
    d.text((48, ly + 10), "Còn trống", fill=TEXT_MUTED, font=f_head, anchor="lm")
    d.rounded_rectangle([170, ly, 196, ly + 20], radius=5, fill=RED)
    d.text((204, ly + 10), "Đã có người", fill=TEXT_MUTED, font=f_head, anchor="lm")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def base_url() -> str:
    if config.PUBLIC_BASE_URL:
        return config.PUBLIC_BASE_URL.rstrip("/")
    dom = config._get("NGROK_DOMAIN")
    return f"https://{dom}" if dom else ""


def save(png: bytes) -> str:
    """Lưu ảnh, trả về đường dẫn công khai (rỗng nếu chưa có địa chỉ công khai)."""
    DIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in DIR.glob("*.png"):  # dọn ảnh cũ
        if now - old.stat().st_mtime > KEEP_SECONDS:
            old.unlink(missing_ok=True)
    name = secrets.token_hex(12)
    (DIR / f"{name}.png").write_bytes(png)
    root = base_url()
    return f"{root}/seatmap/{name}.png" if root else ""


def path_of(name: str):
    if not name.isalnum():
        return None
    p = DIR / f"{name}.png"
    return p if p.exists() else None
