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
BLUE, CYAN_BG, HEAD_BG, CARD_BORDER = (24, 119, 242), (128, 222, 234), (232, 243, 253), (205, 219, 235)
TK_GREY, DARK, DOT_GREY, PRICE_RED = (110, 117, 125), (33, 37, 41), (170, 176, 184), (229, 57, 53)
PICKUP_BG, PICKUP_FG = (232, 246, 236), (27, 122, 58)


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
    """t: phone, name, seats[list], hour 'HH:MM', date 'dd/mm/yyyy', route, price, pickup, code (mã vé, tuỳ chọn).
    Giống thẻ vé ở trang tìm vé Vexere (có màu) + điểm đón. Ảnh chỉ có thông tin của chính khách đặt vé."""
    import io

    from PIL import Image, ImageDraw

    S = 2  # vẽ gấp đôi cho nét
    W, pad, ip = 480 * S, 16 * S, 12 * S
    f_date, f_head, f_bold = _font(17 * S, True), _font(16 * S, True), _font(17 * S, True)
    f_mid, f_small, f_small_b = _font(16 * S), _font(14 * S), _font(14 * S, True)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    seats = t.get("seats") or []
    phone, name = t.get("phone", ""), (t.get("name") or "").upper()
    count = t.get("count") or (f"{len(seats)} vé" if seats else "")
    inner = W - 2 * pad - 2 * ip
    pw = probe.textlength(phone, font=f_head)
    head_lines = _wrap(probe, "• " + name, f_head, inner - pw - 8 * S - probe.textlength(count, font=f_head) - 16 * S)
    head_h = max(1, len(head_lines)) * 24 * S + 20 * S
    # dòng chuyến: giờ ● ngày ● tuyến (tuyến xuống dòng nếu dài)
    dot = "  ●  "
    first = [(t.get("hour", ""), f_bold, DARK), (dot, f_small, DOT_GREY), (t.get("date", ""), f_bold, DARK)]
    first = [x for x in first if x[0]]
    fw = sum(probe.textlength(x[0], font=x[1]) for x in first)
    route = t.get("route", "")
    route_same_line = route and fw + probe.textlength(dot + route, font=f_mid) <= inner
    route_lines = [] if route_same_line or not route else _wrap(probe, route, f_mid, inner)
    pickup_lines = _wrap(probe, t["pickup"], f_small_b, inner - 20 * S - probe.textlength("Điểm đón:", font=f_small)) \
        if t.get("pickup") else []
    body_h = (12 * S + 30 * S + len(route_lines) * 26 * S + 32 * S + (28 * S if t.get("code") else 0)
              + (len(pickup_lines) * 22 * S + 18 * S if pickup_lines else 0) + 6 * S)
    top = 42 * S
    H = top + head_h + body_h + pad
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.text((pad, 12 * S), t.get("date", ""), fill=BLUE, font=f_date)
    x0, x1, y0 = pad, W - pad, top
    d.rounded_rectangle([x0, y0, x1, H - pad], radius=10 * S, fill="white", outline=CARD_BORDER, width=2 * S)
    d.rounded_rectangle([x0 + S, y0 + S, x1 - S, y0 + head_h], radius=10 * S, fill=HEAD_BG)
    d.rectangle([x0 + S, y0 + head_h - 10 * S, x1 - S, y0 + head_h], fill=HEAD_BG)
    d.line([x0, y0 + head_h, x1, y0 + head_h], fill=CARD_BORDER, width=S)
    # đầu thẻ: SĐT (nền xanh ngọc) • HỌ TÊN ............ N vé
    hx, hy = x0 + ip, y0 + 10 * S
    d.rounded_rectangle([hx - 3 * S, hy - 2 * S, hx + pw + 3 * S, hy + 22 * S], radius=3 * S, fill=CYAN_BG)
    d.text((hx, hy), phone, fill=DARK, font=f_head)
    for i, line in enumerate(head_lines):
        d.text((hx + pw + 8 * S, hy + i * 24 * S), line, fill=DARK, font=f_head)
    d.text((x1 - ip, hy), count, fill=DARK, font=f_head, anchor="ra")
    # thân thẻ
    x, y = x0 + ip, y0 + head_h + 12 * S
    for text, font, color in first:
        d.text((x, y + (3 * S if font is f_small else 0)), text, fill=color, font=font)
        x += probe.textlength(text, font=font)
    if route_same_line:
        d.text((x, y + 3 * S), dot, fill=DOT_GREY, font=f_small)
        x += probe.textlength(dot, font=f_small)
        d.text((x, y + S), route, fill=DARK, font=f_mid)
    y += 30 * S
    for line in route_lines:
        d.text((x0 + ip, y), line, fill=DARK, font=f_mid)
        y += 26 * S
    d.text((x0 + ip, y), "Đã đặt", fill=TK_GREY, font=f_mid)
    sx = x0 + ip + probe.textlength("Đã đặt", font=f_mid) + 8 * S
    d.text((sx, y), ", ".join(seats), fill=BLUE, font=f_bold)
    if t.get("price"):
        d.text((x1 - ip, y), t["price"], fill=PRICE_RED, font=f_bold, anchor="ra")
    y += 32 * S
    if t.get("code"):
        d.text((x0 + ip, y), t["code"], fill=BLUE, font=f_bold)
        cx = x0 + ip + probe.textlength(t["code"], font=f_bold) + 6 * S
        d.text((cx, y + 2 * S), f"({count})", fill=TK_GREY, font=f_small)
        y += 28 * S
    if pickup_lines:
        bh = len(pickup_lines) * 22 * S + 10 * S
        d.rounded_rectangle([x0 + ip, y, x1 - ip, y + bh], radius=6 * S, fill=PICKUP_BG)
        lx = x0 + ip + 10 * S
        d.text((lx, y + 5 * S), "Điểm đón:", fill=PICKUP_FG, font=f_small)
        tx = lx + probe.textlength("Điểm đón:", font=f_small) + 6 * S
        for i, line in enumerate(pickup_lines):
            d.text((tx, y + 5 * S + i * 22 * S), line, fill=PICKUP_FG, font=f_small_b)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
