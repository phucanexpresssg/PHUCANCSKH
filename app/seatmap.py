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
    """Lưu ảnh, trả về đường dẫn file trên máy (kênh chat tải thẳng file lên, không cần địa chỉ công khai)."""
    DIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in DIR.glob("*.png"):  # dọn ảnh cũ
        if now - old.stat().st_mtime > KEEP_SECONDS:
            old.unlink(missing_ok=True)
    name = secrets.token_hex(12)
    path = DIR / f"{name}.png"
    path.write_bytes(png)
    return str(path)


def path_of(name: str):
    if not name.isalnum():
        return None
    p = DIR / f"{name}.png"
    return p if p.exists() else None


# ---------------- Ảnh thông tin vé gửi khách (giống thẻ vé trên Vexere) ----------------
BLUE, CYAN_BG, HEAD_BG, CARD_BORDER = (31, 111, 178), (128, 222, 234), (241, 243, 245), (214, 218, 223)
GREY, DARK, OK_GREEN = (140, 146, 153), (40, 44, 52), (30, 150, 75)


def _wrap(d, text: str, font, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if d.textlength(t, font=font) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def render_ticket(t: dict) -> bytes:
    """t: phone, name, birth_year, seats[list], hour 'HH:MM', date 'dd/mm/yyyy', route, price, pickup.
    Ảnh chỉ có thông tin của chính khách đặt vé."""
    import io

    from PIL import Image, ImageDraw

    S = 2  # vẽ gấp đôi cho nét
    W, pad = 460 * S, 16 * S
    f_date, f_head, f_big = _font(17 * S, True), _font(16 * S, True), _font(17 * S)
    f_mid, f_small, f_status = _font(15 * S), _font(14 * S), _font(15 * S, True)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    seats = t.get("seats") or []
    who = " ".join(x for x in (t.get("name", "").upper(), t.get("birth_year", "")) if x)
    count = t.get("count") or (f"{len(seats)} vé" if seats else "")
    phone_w = probe.textlength(t.get("phone", ""), font=f_head) + 8 * S
    head_lines = _wrap(probe, "• " + who, f_head, W - 2 * pad - phone_w - probe.textlength(count, font=f_head) - 30 * S)
    head_h = max(1, len(head_lines)) * 24 * S + 18 * S
    trip = " • ".join(x for x in (t.get("hour", ""), t.get("date", ""), t.get("route", "")) if x)
    trip_lines = _wrap(probe, trip, f_big, W - 2 * pad - 16 * S)
    pickup_lines = _wrap(probe, f"Điểm đón: {t['pickup']}", f_small, W - 2 * pad - 16 * S) if t.get("pickup") else []
    body_h = 14 * S + len(trip_lines) * 28 * S + 30 * S + len(pickup_lines) * 22 * S + 14 * S
    top = 40 * S
    H = top + head_h + body_h + pad
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.text((pad, 12 * S), t.get("date", ""), fill=BLUE, font=f_date)
    x0, x1, y0 = pad, W - pad, top
    d.rounded_rectangle([x0, y0, x1, H - pad], radius=8 * S, fill="white", outline=CARD_BORDER, width=2 * S)
    d.rounded_rectangle([x0 + S, y0 + S, x1 - S, y0 + head_h], radius=8 * S, fill=HEAD_BG)
    d.rectangle([x0 + S, y0 + head_h - 8 * S, x1 - S, y0 + head_h], fill=HEAD_BG)
    d.line([x0, y0 + head_h, x1, y0 + head_h], fill=CARD_BORDER, width=S)
    # dòng đầu: SĐT (tô xanh) • HỌ TÊN NĂM SINH ............ N vé
    hx, hy = x0 + 10 * S, y0 + 9 * S
    pw = probe.textlength(t.get("phone", ""), font=f_head)
    d.rectangle([hx - 2 * S, hy - S, hx + pw + 2 * S, hy + 21 * S], fill=CYAN_BG)
    d.text((hx, hy), t.get("phone", ""), fill=DARK, font=f_head)
    for i, line in enumerate(head_lines):
        d.text((hx + pw + 6 * S, hy + i * 24 * S), line, fill=DARK, font=f_head)
    d.text((x1 - 10 * S, hy), count, fill=DARK, font=f_head, anchor="ra")
    # thân thẻ
    y = y0 + head_h + 14 * S
    for line in trip_lines:
        d.text((x0 + 10 * S, y), line, fill=GREY, font=f_big)
        y += 28 * S
    d.text((x0 + 10 * S, y), "Đã đặt", fill=OK_GREEN, font=f_status)
    sx = x0 + 10 * S + probe.textlength("Đã đặt", font=f_status) + 8 * S
    d.text((sx, y), ", ".join(seats), fill=BLUE, font=f_mid)
    if t.get("price"):
        d.text((x1 - 10 * S, y), t["price"], fill=GREY, font=f_mid, anchor="ra")
    y += 30 * S
    for line in pickup_lines:
        d.text((x0 + 10 * S, y), line, fill=GREY, font=f_small)
        y += 22 * S
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
