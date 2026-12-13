"""Tra sơ đồ giường trên trang quản lý nhà xe Vexere (nhaxe.vexere.com) – CHỈ XEM, không đặt/giữ/hủy.

Dùng lại phiên đăng nhập đã lưu bằng xem_vexere.bat (data/vexere_profile), không lưu mật khẩu.
Mỗi tuyến trên Vexere có 1 mã (số t=... trên thanh địa chỉ), khai trong .env:
  VEXERE_ROUTES=Sài Gòn - Nha Trang=2039098;Sài Gòn - Nha Trang (VIP)=...;Nha Trang - Sài Gòn=...
"""

import datetime as dt
import logging
import queue
import os
import re
import threading
import time

from . import config

log = logging.getLogger("phucan.vexere")

BASE_URL = "https://nhaxe.vexere.com/"
PROFILE = config.ROOT / "data" / "vexere_profile"
CACHE_SECONDS = 60

ROUTES: dict[str, str] = {}
DEFAULT_ROUTES = "Sài Gòn - Nha Trang=2039098;Sài Gòn - Nha Trang (VIP)=2039106;Nha Trang - Sài Gòn=2038894;Nha Trang - Sài Gòn (VIP)=2038913;Vũng Tàu - Nha Trang (VIP)=18165026;Nha Trang - Vũng Tàu (VIP)=18164927"
for _item in (config._get("VEXERE_ROUTES") or DEFAULT_ROUTES).split(";"):
    _name, _, _rid = _item.rpartition("=")
    if _name.strip() and _rid.strip().isdigit():
        ROUTES[_name.strip()] = _rid.strip()

# Đọc sơ đồ ghế đang hiển thị: vị trí "tầng_hàng_cột", mã ghế, trống hay không
_READ_JS = r"""() => {
  const loggedIn = !!document.querySelector('#bms-header');
  const head = [...document.querySelectorAll('.text-bold')].map(e => e.textContent.trim());
  const prices = [...document.querySelectorAll('.guide-seat-group-bks span')].map(e => e.textContent.trim());
  const sheet = document.querySelector('.vbooking-sheet');
  if (!sheet) return {seats: [], head, prices, loggedIn};
  let cells = [...sheet.querySelectorAll('ul.vbooking-coach li.seat')];
  if (!cells.length) cells = [...sheet.querySelectorAll('li.seat, [data-position]')];  // xe VIP xếp khác
  const hasEmpty = cells.some(c => c.classList.contains('empty-ticket'));
  const seats = [], seen = new Set();
  for (const li of cells) {
    const text = li.innerText || '';
    let code = (li.querySelector('.seat-code')?.textContent || '').trim();
    if (!code) {  // mã phòng VIP có thể không nằm trong .seat-code: lấy dòng đầu của ô
      const m = text.trim().match(/^(VIP\s?\d{1,2}|[A-D]\d{1,2})\b/i) || text.match(/VIP\s?\d{1,2}/i);
      if (m) code = m[1] || m[0];
    }
    code = code.replace(/\s/g, '').toUpperCase();
    if (!/^(VIP\d{1,2}|[A-D]\d{1,2})$/.test(code) || seen.has(code)) continue;
    seen.add(code);
    // ô đã giữ ghi "B: <tài khoản>" (bấm B xong là có, kể cả khi lớp CSS chưa đổi)
    const rest = text.replace(/^\s*\S+/, '');
    const free = (hasEmpty ? li.classList.contains('empty-ticket') && !li.querySelector('.booking, .paid, .lock-seat')
                           : !/\d{4}/.test(rest)) && !/(^|\s)B:\s*\S/.test(text);
    const r = li.getBoundingClientRect();
    seats.push({code, pos: li.getAttribute('data-position') || '', free, x: Math.round(r.left), y: Math.round(r.top), el: li});
  }
  if (seats.some(s => !/^\d+_\d+_\d+$/.test(s.pos))) {
    // không có vị trí tầng_hàng_cột => tự xếp theo chỗ nằm trên màn hình; VIP1-10 tầng 1, VIP11+ tầng 2
    const floorOf = s => { const m = s.code.match(/^VIP(\d+)/); return m ? (+m[1] > 10 ? 2 : 1) : 1; };
    for (const f of [1, 2]) {
      const g = seats.filter(s => floorOf(s) === f);
      // gom toạ độ lệch nhau vài px vào cùng 1 hàng/cột
      const band = vals => { const u = [...new Set(vals)].sort((a, b) => a - b), out = [];
        for (const v of u) if (!out.length || v - out[out.length - 1] > 20) out.push(v); return out; };
      const idx = (bands, v) => { let k = 0; bands.forEach((b, i) => { if (v >= b - 20) k = i; }); return k + 1; };
      const ys = band(g.map(s => s.y)), xs = band(g.map(s => s.x));
      for (const s of g) s.pos = `${f}_${idx(ys, s.y)}_${idx(xs, s.x)}`;
    }
  }
  for (const s of seats) { s.el.setAttribute('data-bot-pos', s.pos); delete s.el; delete s.x; delete s.y; }
  return {seats, head, prices, loggedIn};
}"""


_TRIP_JS = r"""() => {
  const t = (document.body && document.body.innerText) || '';
  const m = t.match(/(\d{1,2}:\d{2})\s*(?:\(\d{1,2}:\d{2}\))?\s*•\s*(\d{1,2}\/\d{1,2}\/\d{4})\s*•\s*([^•\n]+?)\s*•/);
  return m ? {hour: m[1], date: m[2], route: m[3].trim()} : null;
}"""


# Danh sách các chuyến trong ngày trên trang Vexere (thanh/khung chọn chuyến). Chưa biết chắc giao diện nên gom mọi ô
# chữ ngắn bắt đầu bằng giờ HH:MM (ngoài sơ đồ giường), nhóm theo class; nhóm nhiều ô nhất là danh sách chuyến.
_TRIPS_JS = r"""() => {
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    if (el.closest('.vbooking-sheet') || el.closest('script,style')) continue;
    const t = (el.innerText || '').trim();
    if (!t || t.length > 60) continue;
    const m = t.match(/^(\d{1,2}):(\d{2})(?!\d)/);
    if (!m) continue;
    if ([...el.children].some(c => /^(\d{1,2}):(\d{2})/.test((c.innerText || '').trim()))) continue;  // lấy ô trong cùng
    const hh = m[1].padStart(2, '0') + ':' + m[2];
    out.push({time: hh, tag: el.tagName.toLowerCase(), cls: String(el.className || '').slice(0, 80),
              parent: String((el.parentElement && el.parentElement.className) || '').slice(0, 80),
              text: t.replace(/\d{5,}/g, '…').replace(/\s+/g, ' ').slice(0, 50)});
  }
  return out;
}"""


def pick_trip_times(cands: list[dict]) -> list[str]:
    """Từ các ô có giờ trên trang => danh sách giờ chuyến (nhóm cùng class/cha nhiều ô nhất, >= 2 ô)."""
    groups: dict[str, list[str]] = {}
    for c in cands or []:
        key = f"{c.get('tag')}|{c.get('cls')}|{c.get('parent')}"
        groups.setdefault(key, []).append(c["time"])
    best = max(groups.values(), key=lambda g: len(set(g)), default=[])
    times = sorted(set(best))
    return times if len(times) >= 2 else []


def _same_route(a: str, b: str) -> bool:
    n = lambda x: re.sub(r"\s+", " ", (x or "").replace("–", "-")).strip().lower()
    return n(a) == n(b)


def trip_problem(trip: dict | None, route: str, date: str, hour: str) -> str:
    """Trang Vexere đang mở đúng chuyến chưa (theo dòng tiêu đề chuyến). '' = đúng hoặc không đọc được tiêu đề."""
    if not trip:
        return ""
    got = f"{trip.get('route')} {trip.get('hour')} {trip.get('date')}"
    if not _same_route(trip.get("route", ""), route):
        return f"trang đang mở tuyến \"{trip.get('route')}\" ({got}), không phải {route}"
    try:
        if normalize_date(trip.get("date", "")) != normalize_date(date):
            return f"trang đang mở ngày {trip.get('date')}, không phải {date}"
        if normalize_hour(trip.get("hour", "")) != normalize_hour(hour):
            return f"trang đang mở chuyến {trip.get('hour')}, không phải {hour}"
    except VexereError:
        return ""
    return ""


def _seat_sel(pos: str) -> str:
    """Ô giường theo vị trí: vị trí thật của Vexere, hoặc vị trí bot tự gán (xe VIP không có data-position)."""
    return f'.vbooking-sheet li.seat[data-position="{pos}"], [data-bot-pos="{pos}"]'


class VexereError(Exception):
    pass


# tài khoản Vexere bot đăng nhập: vé trống do tài khoản này tạo = bot giữ dở, được phép bấm U điền tiếp
BOT_USER = (config._get("VEXERE_BOT_USER") or "admin1.phucanex").strip().lower()


def enabled() -> bool:
    return config._get("VEXERE_ENABLED", "0") == "1" and bool(ROUTES)


def trip_url(route_id: str, date: str, hour: str) -> str:
    """date 'dd/mm/yyyy', hour 'HH:MM' -> địa chỉ mở thẳng sơ đồ ghế của chuyến."""
    return f"{BASE_URL}#t={route_id}&d={date.replace('/', '.')}&h={hour.replace(':', '.')}"


def normalize_date(text: str) -> str:
    m = re.match(r"\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$", text or "")
    if not m:
        raise VexereError("Ngày đi không hợp lệ, cần dạng dd/mm/yyyy.")
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    if not y:
        import datetime as dt
        y = dt.date.today().year
    y = int(y) + (2000 if int(y) < 100 else 0)
    return f"{d:02d}/{mo:02d}/{y}"


def normalize_hour(text: str) -> str:
    m = re.match(r"\s*(\d{1,2})\s*(?:[:hg.]\s*(\d{1,2})?)?\s*$", (text or "").lower())
    if not m:
        raise VexereError("Giờ chuyến không hợp lệ, cần dạng HH:MM.")
    return f"{int(m.group(1)):02d}:{int(m.group(2) or 0):02d}"


# giờ chạy -> loại xe (mỗi giờ chỉ thuộc 1 loại xe); dùng để sửa khi AI chọn nhầm tuyến thường/VIP
VIP_HOURS = {"Sài Gòn - Nha Trang": {"22:15", "12:15"}, "Nha Trang - Sài Gòn": {"21:30"}}
NORMAL_HOURS = {"Sài Gòn - Nha Trang": {"20:00", "22:30"}, "Nha Trang - Sài Gòn": {"20:30", "21:00"}}


# Trên hệ thống bán vé chỉ có TUYẾN CHÍNH; khách đi chặng giữa (Sài Gòn - Cam Ranh, Phan Rang - Sài Gòn...) thì
# dùng tuyến chính chứa chặng đó.
_SIDE = {
    "Sài Gòn": ["sài gòn", "sai gon", "saigon", "sg", "hcm", "hồ chí minh", "thủ đức", "biên hòa", "biên hoà", "đồng nai",
                "long thành", "trảng bom", "dầu giây", "long khánh", "xuân lộc", "bình dương", "dĩ an", "thuận an",
                "suối tiên", "gò vấp", "bình thạnh", "tân bình", "bình tân", "củ chi", "hóc môn", r"quận \d+", r"q\d+"],
    "Vũng Tàu": ["vũng tàu", "vung tau", "vt", "bà rịa", "phú mỹ"],
    "Nha Trang": ["nha trang", "nt", "cam ranh", "cam lâm", "diên khánh", "phan rang", "tháp chàm", "ninh thuận",
                  "ninh hòa", "ninh hoà", "ninh diêm", "khánh hòa", "phan thiết", "bình thuận", "cà ná"],
}
_MAIN_ENDS = {"sài gòn", "sai gon", "saigon", "sg", "hcm", "hồ chí minh", "nha trang", "nt", "vũng tàu", "vung tau", "vt"}
_VIP_WORD = re.compile(r"vip|limo|cabin|phòng", re.IGNORECASE)


def _unaccent(text: str) -> str:
    """Bỏ dấu từng chữ, GIỮ nguyên độ dài chuỗi (để vị trí khớp với câu gốc)."""
    import unicodedata
    return "".join((unicodedata.normalize("NFD", c)[0] if c != "đ" else "d") for c in (text or "").lower())


_ORIGIN_W = {"từ", "ở", "tu"}                                                   # <nơi đi>
_AFTER_ORIGIN_W = {"ve", "ra", "di", "len", "xuong", "vo", "vao"}            # <nơi đi> về/ra/đi...
_DEST_W = {"về", "đi", "đến", "tới", "ra", "vô", "vào", "di", "den", "toi", "vao"}  # <nơi đến> ("ve" bỏ: lẫn với "vé")


def _places(low: str) -> list[tuple[int, str, str, str]]:
    """[(vị trí, phía, tên khớp, từ đứng trước)] các địa danh trong câu (không phân biệt có dấu/không dấu)."""
    low = (low or "").lower()
    t = _unaccent(low)
    out, taken = [], set()
    for side, names in _SIDE.items():
        for n in sorted(names, key=len, reverse=True):
            for m in re.finditer(r"(?<![a-z0-9])(" + _unaccent(n) + r")(?![a-z0-9])", t):
                if any(i in taken for i in range(m.start(), m.end())):
                    continue
                taken.update(range(m.start(), m.end()))
                before = re.findall(r"\w+", low[max(0, m.start() - 8):m.start()])
                out.append((m.start(), side, n, before[-1] if before else ""))
    return sorted(out)


def direction(text: str) -> str:
    """Chiều khách nói: 'Sài Gòn - Nha Trang', 'Nha Trang - Vũng Tàu'... ('' nếu chưa rõ). Có 1 địa danh thì dựa vào
    từ đứng trước (từ/ở = nơi đi; về/đi/đến/ra = nơi đến)."""
    found = _places(text)
    south = [x for x in found if x[1] != "Nha Trang"]
    north = [x for x in found if x[1] == "Nha Trang"]
    origin = next((x for x in found if x[3] in _ORIGIN_W), None)
    dest = next((x for x in found if x[3] in _DEST_W), None)
    if not origin:  # "SG về", "Sài Gòn ra", "Vũng Tàu đi": địa danh đứng TRƯỚC từ chỉ hướng => nơi đi
        t = _unaccent((text or "").lower())
        for x in found:
            if x[3] in _DEST_W:
                continue
            span = re.match(_unaccent(x[2]), t[x[0]:])
            after = re.match(r"\s*([a-z]+)", t[x[0] + span.end():]) if span else None
            if after and after.group(1) in _AFTER_ORIGIN_W:
                origin = x
                break
    if south and north:
        side = (origin if origin and origin[1] != "Nha Trang" else dest if dest and dest[1] != "Nha Trang"
                else south[0])[1]
        if origin:
            to_nt = origin[1] != "Nha Trang"
        elif dest:
            to_nt = dest[1] == "Nha Trang"
        else:
            to_nt = south[0][0] < north[0][0]
    elif south and (origin or dest):
        side = south[0][1]
        to_nt = bool(origin and origin[1] != "Nha Trang") or not dest
    elif north and (origin or dest) and not (origin and dest):
        return ""  # chỉ biết Nha Trang, chưa biết đầu bên kia
    else:
        return ""
    return f"{side} - Nha Trang" if to_nt else f"Nha Trang - {side}"


def main_route(text: str, vip: bool | None = None) -> tuple[str, bool]:
    """Câu khách nói (vd "sài gòn đi cam ranh vip") -> (tuyến chính trên hệ thống, có phải chặng giữa không).
    Cần đủ 2 đầu; không xác định được thì trả ("", False)."""
    found = _places(text)
    south = [x for x in found if x[1] != "Nha Trang"]
    north = [x for x in found if x[1] == "Nha Trang"]
    if not south or not north:
        return "", False
    route = direction(text)
    if not route:
        return "", False
    if vip is None:
        vip = bool(_VIP_WORD.search(text or ""))
    if f"{route} (VIP)" in ROUTES and (vip or route not in ROUTES):
        route += " (VIP)"
    midway = any(x[2] not in _MAIN_ENDS for x in (south[0], north[0]))
    return route, midway


def fix_hour(route: str, hour: str) -> str:
    """Vũng Tàu → Nha Trang xuất bến 20h10–20h30 nhưng trên hệ thống là chuyến 20:30."""
    try:
        h = normalize_hour(hour)
    except VexereError:
        return hour
    if route.startswith("Vũng Tàu - Nha Trang") and "20:00" <= h < "20:30":
        return "20:30"
    return h


def fix_route(route: str, hour: str) -> str:
    """Chọn đúng tuyến xe thường / VIP theo giờ chạy (AI hay quên chữ (VIP) khi khách chọn chuyến VIP)."""
    if route.replace(" (VIP)", "").strip() not in {r.replace(" (VIP)", "") for r in ROUTES}:
        main, _ = main_route(route.replace("→", " - ").replace("-", " - "), "VIP" in route.upper() or None)
        route = main or route
    base = route.replace(" (VIP)", "").strip()
    try:
        h = normalize_hour(hour)
    except VexereError:
        return route
    if h in VIP_HOURS.get(base, ()) and f"{base} (VIP)" in ROUTES:
        return f"{base} (VIP)"
    if h in NORMAL_HOURS.get(base, ()) and base in ROUTES:
        return base
    if route not in ROUTES and f"{base} (VIP)" in ROUTES:  # tuyến Vũng Tàu chỉ có xe VIP
        return f"{base} (VIP)"
    return route


def layout(seats: list[dict]) -> dict[int, list[list[dict | None]]]:
    """Xếp ghế theo tầng -> hàng -> cột từ data-position 'tầng_hàng_cột'."""
    floors: dict[int, dict[int, dict[int, dict]]] = {}
    for s in seats:
        try:
            f, r, c = (int(x) for x in s["pos"].split("_"))
        except ValueError:
            continue
        floors.setdefault(f, {}).setdefault(r, {})[c] = s
    out = {}
    for f, rows in sorted(floors.items()):
        cols = sorted({c for row in rows.values() for c in row})
        out[f] = [[rows[r].get(c) for c in cols] for r in sorted(rows)]
    return out


def render_map(seats: list[dict]) -> str:
    """Sơ đồ chữ gửi khách: chỉ mã giường và trống/đã có người, KHÔNG có thông tin khách khác."""
    lines = []
    floors = layout(seats)
    names = {1: "Tầng dưới", 2: "Tầng trên"}
    for f, rows in floors.items():
        lines.append(f"{names.get(f, f'Tầng {f}')}:")
        for row in rows:
            cells = []
            for s in row:
                if s is None:
                    continue
                cells.append(f"{'🟢' if s['free'] else '⚫'}{s['code']}")
            if cells:
                lines.append("  ".join(cells))
        lines.append("")
    lines.append("🟢 còn trống   ⚫ đã có người")
    return "\n".join(lines).strip()


def seat_groups(seats: list[dict], n: int, limit: int = 4) -> dict[int, list[list[str]]]:
    """Các nhóm n giường TRỐNG liền nhau (cùng hàng hoặc cùng dãy dọc), theo tầng: {1: [[A1, A2, A3], ...], 2: [...]}."""
    grid: dict[int, dict[tuple[int, int], str]] = {}
    for s in seats:
        try:
            f, r, c = (int(x) for x in str(s.get("pos", "")).split("_")[:3])
        except ValueError:
            continue
        if s.get("free"):
            grid.setdefault(f, {})[(r, c)] = s["code"]
    out: dict[int, list[list[str]]] = {}
    for f, cells in sorted(grid.items()):
        rows = sorted({r for r, _ in cells})
        cols = sorted({c for _, c in cells})
        found = []
        for (r, c) in sorted(cells):
            ci, ri = cols.index(c), rows.index(r)
            for run in ([(r, cc) for cc in cols[ci:ci + n]], [(rr, c) for rr in rows[ri:ri + n]]):
                if len(run) == n and all(x in cells for x in run):
                    g = [cells[x] for x in run]
                    if g not in found:
                        found.append(g)
        if found:
            out[f] = found[:limit]
    return out


def seat_hints(seats: list[dict]) -> str:
    """Giường trống theo tầng + nhóm giường liền nhau: để bot tự xếp khi khách xin tầng dưới / liền nhau."""
    names = {1: "tầng dưới", 2: "tầng trên"}
    by_floor: dict[int, list[str]] = {}
    for s in seats:
        if s.get("free"):
            try:
                f = int(str(s.get("pos", "")).split("_")[0])
            except ValueError:
                continue
            by_floor.setdefault(f, []).append(s["code"])
    if not by_floor:
        return ""
    lines = ["Còn trống " + "; ".join(f"{names.get(f, f'tầng {f}')}: {', '.join(c)}" for f, c in sorted(by_floor.items()))]
    for n in (2, 3, 4):
        g = seat_groups(seats, n)
        txt = "; ".join(f"{names.get(f, f'tầng {f}')}: " + " | ".join("+".join(x) for x in gs) for f, gs in g.items())
        lines.append(f"Nhóm {n} giường liền nhau còn trống: {txt or 'KHÔNG còn'}")
    return "\n".join(lines)


# Giường/phòng KHÔNG được bán (luôn coi như đã có người, tô đỏ trên sơ đồ, bot không giữ). Thêm bằng
# VEXERE_BLOCKED_SEATS=VIP21,A16 trong .env
BLOCKED_SEATS = {"VIP21"} | {x.strip().upper() for x in os.getenv("VEXERE_BLOCKED_SEATS", "").split(",") if x.strip()}


def block_seats(seats: list[dict]) -> list[dict]:
    """Đánh dấu các giường không bán là đã có người."""
    for s in seats or []:
        if str(s.get("code", "")).replace(" ", "").upper() in BLOCKED_SEATS:
            s["free"] = False
    return seats


def summarize(route: str, date: str, hour: str, data: dict) -> str:
    block_seats(data.get("seats") or [])
    bad = trip_problem(data.get("trip"), route, date, hour)
    if bad:
        return f"NOT_FOUND: {bad}."
    seats = data.get("seats") or []
    free = [s["code"] for s in seats if s["free"]]
    if not seats:
        return f"NOT_FOUND: không thấy sơ đồ ghế chuyến {hour} ngày {date} tuyến {route} (có thể chưa mở bán hoặc không có chuyến)."
    # giờ chuyến đang mở trên trang (xe VIP có thể ghi kèm chữ, vd "22:15 - VIP") => so khớp theo chuỗi con
    times = [h for h in data.get("head") or [] if h and re.search(r"\d{1,2}:\d{2}", h)]
    if times and not any(hour in h for h in times):
        return (f"NOT_FOUND: Vexere không có chuyến {hour} ngày {date} tuyến {route} "
                f"(trên trang thấy: {', '.join(times[:6])}).")
    return (f"OK: chuyến {hour} ngày {date}, tuyến {route}: còn {len(free)}/{len(seats)} giường trống"
            f" ({', '.join(free) if free else 'hết chỗ'}).\n"
            + (seat_hints(seats) + "\n" if free else "") +
            "SƠ ĐỒ CHỮ (chỉ dùng khi không gửi được ảnh):\n" + render_map(seats))


def worker_count() -> int:
    """Số trình duyệt Vexere chạy song song (VEXERE_WORKERS trong .env, mặc định 2, tối đa 4)."""
    try:
        return max(1, min(4, int(config._get("VEXERE_WORKERS", "2"))))
    except ValueError:
        return 2


def _profile(idx: int):
    return PROFILE if idx == 0 else PROFILE.parent / f"vexere_profile_{idx + 1}"


_SKIP_COPY = ("Singleton*", "*.lock", "lockfile", "LOCK", "Cache", "Code Cache", "GPUCache", "DawnCache",
              "GrShaderCache", "ShaderCache", "GraphiteDawnCache", "Crashpad", "Service Worker", "component_crx_cache")


def _copy_profiles(n: int) -> None:
    """Trình duyệt phụ dùng BẢN SAO phiên đăng nhập của trình duyệt chính (chép lại mỗi lần bot bật, trước khi mở
    trình duyệt nào) => đăng nhập lại ở trình duyệt chính là đủ."""
    import shutil
    if not PROFILE.exists():
        return
    for i in range(1, n):
        dst = _profile(i)
        shutil.rmtree(dst, ignore_errors=True)
        try:
            shutil.copytree(PROFILE, dst, ignore=shutil.ignore_patterns(*_SKIP_COPY), dirs_exist_ok=True)
        except shutil.Error as e:  # vài tệp đang bị khóa: bỏ qua, phần còn lại vẫn dùng được
            log.warning("Chép phiên đăng nhập Vexere cho trình duyệt %d thiếu %d tệp", i + 1, len(e.args[0]))
        except OSError:
            log.exception("Không chép được phiên đăng nhập Vexere cho trình duyệt %d", i + 1)


class _Worker:
    """Mỗi trình duyệt chạy trong 1 luồng riêng (Playwright không chạy chung nhiều luồng). Có nhiều trình duyệt (mỗi
    cái 1 hồ sơ riêng, không đụng nhau chỗ nhớ tuyến) cùng lấy việc từ 1 hàng đợi => nhiều khách được tra/giữ chỗ
    cùng lúc."""

    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None  # trình duyệt chính (giữ tên cũ cho công cụ chạy thử)
        self.threads: list[threading.Thread | None] = []
        self.disabled: set[int] = set()  # trình duyệt phụ hết phiên đăng nhập => không dùng nữa
        self.started = False
        self._start_lock = threading.Lock()
        self.cache: dict[str, tuple[float, tuple]] = {}

    def _ensure_threads(self) -> None:
        with self._start_lock:
            if not self.started:
                n = worker_count()
                _copy_profiles(n)
                self.threads = [None] * n
                self.started = True
            for i, t in enumerate(self.threads):
                if i in self.disabled or (t and t.is_alive()):
                    continue
                t = threading.Thread(target=self._loop, args=(i,), daemon=True, name=f"vexere{i + 1}")
                self.threads[i] = t
                t.start()
            self.thread = self.threads[0]

    def _call(self, kind: str, args: tuple, timeout: float):
        self._ensure_threads()
        box: queue.Queue = queue.Queue()
        self.q.put((kind, args, box))
        try:
            ok, out = box.get(timeout=timeout)
        except queue.Empty:
            raise VexereError("Vexere phản hồi quá lâu.")
        if not ok:
            raise VexereError(out)
        return out

    def ask(self, route: str, date: str, hour: str, timeout: float = 600) -> tuple[str, list]:
        key = f"{route}|{date}|{hour}"
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
        out = self._call("read", (route, date, hour), timeout)
        if out and out[1]:  # chỉ nhớ lần đọc được sơ đồ (lỗi thì lần sau tra lại)
            self.cache[key] = (time.time(), out)
        return out

    def diag(self, route: str, date: str, hour: str, timeout: float = 180) -> dict:
        return self._call("diag", (route, date, hour), timeout)

    @staticmethod
    def _diag(ctx, route: str, date: str, hour: str) -> dict:
        """Mở chuyến và kể lại bot nhìn thấy gì (để so tuyến thường với VIP). Che số, không lấy tên khách."""
        page, ok = _Worker._open_trip(ctx, route, date, hour)
        info = page.evaluate("""() => {
          const q = s => document.querySelectorAll(s).length;
          const li = document.querySelector('.vbooking-sheet li.seat, li.seat, [class*=seat]');
          return {url: location.href, bold: [...document.querySelectorAll('.text-bold')].map(e => e.textContent.trim()).slice(0, 12),
                  sheet: q('.vbooking-sheet'), coach: q('ul.vbooking-coach'), li_seat: q('li.seat'),
                  seat_code: q('.seat-code'), any_seat: q('[class*=seat]'),
                  sample_class: li ? li.className : '', sample_html: li ? li.outerHTML.slice(0, 600) : ''};
        }""") or {}
        data = page.evaluate(_READ_JS) or {}
        info["ok"] = ok
        info["read"] = summarize(route, date, hour, data).split("\n")[0]
        # chỉ giữ cấu trúc ô giường: bỏ chữ (tên khách...) trừ mã giường, bỏ title/alt, che số
        html = re.sub(r'\s(title|alt|data-name|data-phone)="[^"]*"', "", info.get("sample_html", ""))
        html = re.sub(r">([^<]+)<", lambda m: ">" + (m.group(1) if SEAT_RE.fullmatch(m.group(1).strip()) or
                                                     not m.group(1).strip() else "…") + "<", html)
        info["sample_html"] = re.sub(r"\d{5,}", lambda m: "9" * len(m.group()), html)
        try:
            page.screenshot(path=str(config.ROOT / "data" / "vexere_chan_doan.png"), full_page=True)
        except Exception:
            pass
        return info

    def note(self, route: str, date: str, hour: str, seat: str, text: str, phone: str, timeout: float = 90) -> str:
        return self._call("note", (route, date, hour, seat, text, phone), timeout)

    def lookup(self, phone: str, timeout: float = 60) -> dict:
        key = f"sdt|{phone}"
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        out = self._call("lookup", (phone,), timeout)
        self.cache[key] = (time.time(), out)
        return out

    def hold(self, route: str, date: str, hour: str, seat: str, info: dict, timeout: float = 720) -> str:
        self.cache = {k: v for k, v in self.cache.items() if k.startswith("sdt|")}  # sơ đồ đổi sau khi giữ
        return self._call("hold", (route, date, hour, seat, info), timeout)

    def move(self, old: dict, new: dict, phone: str, timeout: float = 150) -> str:
        self.cache = {k: v for k, v in self.cache.items() if k.startswith("sdt|")}
        return self._call("move", (old, new, phone), timeout)

    def _loop(self, idx: int = 0):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self._fail_all("Máy chưa cài playwright (chạy xem_vexere.bat một lần).")
            return
        with sync_playwright() as p:
            ctx = None
            while True:
                item = self.q.get()
                if item is None:  # lệnh đóng
                    try:
                        ctx and ctx.close()
                    except Exception:
                        pass
                    return
                kind, args, box = item
                try:
                    if ctx is None:
                        ctx = p.chromium.launch_persistent_context(
                            str(_profile(idx)), headless=config._get("VEXERE_HEADLESS", "1") != "0")
                    fn = {"read": self._read, "hold": self._hold, "note": self._note, "lookup": self._lookup,
                          "move": self._move, "diag": self._diag, "trips": self._trips}[kind]
                    box.put((True, fn(ctx, *args)))
                except VexereError as e:
                    if idx > 0 and str(e).startswith("NEED_LOGIN"):
                        # bản sao phiên đăng nhập hết hạn => trả việc cho trình duyệt khác, tắt trình duyệt phụ này
                        log.warning("Trình duyệt Vexere %d chưa đăng nhập => tắt, dùng trình duyệt chính", idx + 1)
                        self.disabled.add(idx)
                        self.q.put(item)
                        try:
                            ctx and ctx.close()
                        except Exception:
                            pass
                        return
                    box.put((False, str(e)))
                except Exception as e:  # trình duyệt chết => mở lại ở lần sau
                    log.exception("Lỗi Vexere (%s)", kind)
                    box.put((False, f"Lỗi Vexere: {str(e).splitlines()[0][:150]}"))
                    try:
                        ctx and ctx.close()
                    except Exception:
                        pass
                    ctx = None

    def _fail_all(self, msg: str):
        while True:
            item = self.q.get()
            if item is None:
                return
            item[-1].put((False, msg))

    @staticmethod
    def _open_trip(ctx, route: str, date: str, hour: str, tries: int = 6):
        """Mở đúng chuyến. Trang mở sai tuyến/ngày/giờ thì tự tìm lại (tối đa `tries` lượt, mỗi lượt đã thử
        nhiều cách); chỉ khi vẫn sai mới báo WRONG_TRIP (không bao giờ tra/giữ trên chuyến sai)."""
        for i in range(tries):
            try:
                return _Worker._open_trip_once(ctx, route, date, hour)
            except VexereError as e:
                if not str(e).startswith("WRONG_TRIP") or i == tries - 1:
                    raise
                log.warning("Lượt %d mở vẫn sai chuyến (%s), tìm lại từ đầu", i + 1, e)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                try:
                    page.goto("about:blank")
                    page.wait_for_timeout(2000)
                except Exception:
                    pass

    @staticmethod
    def _open_trip_once(ctx, route: str, date: str, hour: str):
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        # PHÒNG TRƯỚC: ghi sẵn mã tuyến cần mở vào chỗ trang Vexere tự nhớ, để trang mở đúng tuyến ngay lần đầu
        # (trình duyệt vừa bật, chưa ở trang Vexere => vào trang chủ Vexere trước để ghi được)
        if "vexere.com" not in (page.url or ""):
            try:
                page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#bms-header", timeout=15000)
            except Exception:
                pass
        if _set_remembered_route(page, route):
            log.info("Đã đặt sẵn tuyến %s cho trang Vexere trước khi mở", route)
        try:
            page.goto("about:blank")
        except Exception:  # trang trước đang tự chuyển hướng dở => đợi chút rồi đi tiếp
            page.wait_for_timeout(1000)
        page.goto(trip_url(ROUTES[route], date, hour), wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector(".vbooking-sheet li.seat, .vbooking-sheet [data-position], .vbooking-sheet .seat-code",
                                   timeout=20000)
            page.wait_for_timeout(1500)  # chờ sơ đồ vẽ xong
        except Exception:
            pass
        else:
            bad = trip_problem(page.evaluate(_TRIP_JS), route, date, hour)
            # Vexere hay mở tuyến cũ/mặc định (vd Sài Gòn - Nha Trang 20:00) thay vì tuyến trên địa chỉ
            # => thử lần lượt: đổi lại địa chỉ (#), rồi tải lại hẳn trang với đúng địa chỉ
            for how in ("hash", "storage", "hash", "reload"):
                if not bad:
                    break
                log.warning("Vexere mở sai chuyến (%s), thử lại kiểu %s", bad, how)
                bad = _retry_trip(page, how, route, date, hour)
            if bad:
                _dump_page(page, "mo_sai_chuyen")
                _dump_storage(page, "mo_sai_chuyen")
                try:
                    page.screenshot(path=str(config.ROOT / "data" / "vexere_mo_sai_chuyen.png"))
                except Exception:
                    pass
                raise VexereError(f"WRONG_TRIP: {bad}. Bot KHÔNG tra/giữ chỗ trên chuyến này.")
            return page, True
        data = page.evaluate(_READ_JS) or {}
        if not data.get("loggedIn"):
            # trang chậm: chờ thêm cho chắc là đã đăng nhập (thanh trên cùng) hay đang ở trang đăng nhập
            try:
                page.wait_for_selector("#bms-header, input[type=password]", timeout=15000)
            except Exception:
                pass
            login_form = page.locator("input[type=password]").count() > 0 or re.search(r"login|dang-?nhap|signin",
                                                                                         page.url, re.I)
            if login_form:
                try:
                    page.screenshot(path=str(config.ROOT / "data" / "vexere_can_dang_nhap.png"))
                except Exception:
                    pass
                raise VexereError("NEED_LOGIN: phiên đăng nhập Vexere đã hết, nhân viên chạy xem_vexere.bat để đăng "
                                  "nhập lại.")
            if not page.locator("#bms-header").count():
                _dump_page(page, "trang_chua_tai_xong")
                try:
                    page.screenshot(path=str(config.ROOT / "data" / "vexere_trang_chua_tai_xong.png"), full_page=True)
                except Exception:
                    pass
                raise VexereError(f"PAGE_NOT_LOADED: trang Vexere chưa tải xong (không thấy trang đăng nhập, cũng không "
                                  f"thấy sơ đồ) – {page.url[:120]}. Ảnh: data\\vexere_trang_chua_tai_xong.png")
            try:  # đã đăng nhập, trang vừa tải xong => chờ sơ đồ thêm 1 lần
                page.wait_for_selector(".vbooking-sheet li.seat, .vbooking-sheet [data-position], "
                                       ".vbooking-sheet .seat-code", timeout=15000)
                page.wait_for_timeout(1500)
                bad = trip_problem(page.evaluate(_TRIP_JS), route, date, hour)
                for how in ("hash", "storage", "hash"):
                    if not bad:
                        break
                    bad = _retry_trip(page, how, route, date, hour)
                if bad:
                    raise VexereError(f"WRONG_TRIP: {bad}. Bot KHÔNG tra/giữ chỗ trên chuyến này.")
                return page, True
            except VexereError:
                raise
            except Exception:
                pass
        # đăng nhập rồi mà không thấy sơ đồ => lưu trang + ảnh để xem vì sao (hay gặp ở xe VIP)
        tag = "vip" if "VIP" in route else "thuong"
        _dump_page(page, f"khong_thay_so_do_{tag}")
        try:
            page.screenshot(path=str(config.ROOT / "data" / f"vexere_khong_thay_so_do_{tag}.png"), full_page=True)
        except Exception:
            pass
        return page, False

    def _lookup(self, ctx, phone: str) -> dict:
        """Gõ SĐT vào ô tìm kiếm (ô tra SĐT / mã vé) của Vexere, đếm vé đã đi và vé đã hủy của khách."""
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if "nhaxe.vexere.com" not in page.url:
            page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector("#bms-header", timeout=20000)
        except Exception:
            raise VexereError("NEED_LOGIN: phiên đăng nhập Vexere đã hết, nhân viên chạy xem_vexere.bat để đăng nhập lại.")
        found = page.evaluate(_FIND_SEARCH_JS)
        if not found:
            _dump_page(page, "khong_thay_o_tim")
            raise VexereError("SEARCH_NOT_FOUND: không thấy ô tra SĐT/mã vé trên Vexere.")
        box = page.locator('[data-bot-search="1"]').first
        box.click()
        box.fill("")
        box.press_sequentially(phone, delay=30)
        box.press("Enter")
        page.wait_for_timeout(3500)
        cards = page.evaluate(_TICKET_CARDS_JS, phone) or []
        if not cards and phone[-9:] in re.sub(r"\D", "", page.evaluate("document.body.innerText") or ""):
            _dump_page(page, "khong_doc_duoc_ket_qua")  # có kết quả nhưng chưa đọc được => để chỉnh
            raise VexereError("PARSE_FAILED: có kết quả tìm SĐT nhưng bot chưa đọc được danh sách vé.")
        out = parse_ticket_cards(cards)
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return out

    def _trips(self, ctx, route: str, date: str, hour: str) -> list[str]:
        """Giờ các chuyến của tuyến trong ngày, đọc trên trang Vexere ([] nếu không đọc được)."""
        page, ok = self._open_trip(ctx, route, date, hour)
        cands = page.evaluate(_TRIPS_JS) or []
        times = pick_trip_times(cands)
        try:  # ghi lại các ô có giờ để kiểm tra/chỉnh cách đọc (không có tên/SĐT khách)
            (config.ROOT / "data" / "vexere_lich_chuyen.txt").write_text(
                f"{route} {date}\nĐỌC ĐƯỢC: {times}\n" + "\n".join(
                    f"{c['time']} | {c['tag']}.{c['cls']} | cha: {c['parent']} | {c['text']}" for c in cands[:80]),
                encoding="utf-8")
        except Exception:
            pass
        return times

    def _read(self, ctx, route: str, date: str, hour: str) -> tuple[str, list]:
        page, ok = self._open_trip(ctx, route, date, hour)
        data = page.evaluate(_READ_JS) or {}
        data["trip"] = page.evaluate(_TRIP_JS)
        if ok and not data.get("seats"):  # có sơ đồ nhưng không đọc được mã giường (giao diện khác, vd xe VIP)
            _dump_page(page, "khong_doc_duoc_so_do_" + ("vip" if "VIP" in route else "thuong"))
        text = summarize(route, date, hour, data)
        return text, (data.get("seats") or []) if text.startswith("OK") else []

    def _hold(self, ctx, route: str, date: str, hour: str, seat: str, info: dict) -> str:
        """Bọc _hold_steps: lỗi thì ghi rõ đang ở BƯỚC nào + chụp màn hình data/vexere_loi_giu_cho.png để sửa."""
        self._step = "mở chuyến"
        try:
            out = self._hold_steps(ctx, route, date, hour, seat, info)
            log.info("Giữ chỗ %s xong (bước cuối: %s)", seat, self._step)
            return out
        except Exception as e:
            page = ctx.pages[0] if ctx.pages else None
            if page is not None:
                try:
                    page.screenshot(path=str(config.ROOT / "data" / "vexere_loi_giu_cho.png"))
                except Exception:
                    pass
            msg = str(e).split("\n")[0][:220]
            log.warning("Giữ chỗ %s lỗi ở bước [%s]: %s", seat, self._step, msg)
            if isinstance(e, VexereError) and re.match(r"(SEAT_TAKEN|SEAT_NOT_FOUND|NEED_LOGIN|INFO_MISSING|WRONG_TRIP|PAGE_NOT_LOADED)", msg):
                raise
            raise VexereError(f"lỗi ở bước [{self._step}]: {msg}") from e

    def _hold_steps(self, ctx, route: str, date: str, hour: str, seat: str, info: dict) -> str:
        """Giữ 1 giường, làm liền một mạch như nhân viên:
        bấm B (giữ chỗ) -> bấm U ở vé vừa giữ -> điền SĐT, họ tên, năm sinh, ghi chú -> Cập nhật -> mở U kiểm tra lại."""
        page, ok = self._open_trip(ctx, route, date, hour)
        data = page.evaluate(_READ_JS) or {}
        if not ok or not summarize(route, date, hour, data).startswith("OK"):
            raise VexereError(f"Không mở được chuyến {hour} ngày {date}.")
        match = [s for s in data["seats"] if s["code"].upper() == seat.upper()]
        if not match:
            raise VexereError(f"SEAT_NOT_FOUND: chuyến này không có giường {seat}.")
        pos = match[0]["pos"]
        if not match[0]["free"]:
            # giường đã có vé: nếu là vé của chính khách này / vé bot giữ dở -> bấm U điền tiếp
            if self._adopt(page, pos, seat, info, allow_blank=False):
                return f"OK: đã giữ giường {seat} (cập nhật vé có sẵn)."
            raise VexereError(f"SEAT_TAKEN: giường {seat} vừa có người đặt.")
        # 0) ngay trước khi bấm B: đọc lại tiêu đề chuyến; trang đã nhảy sang chuyến khác thì tìm lại đúng chuyến
        self._step = "kiểm tra lại chuyến trước khi bấm B"
        if trip_problem(page.evaluate(_TRIP_JS), route, date, hour):
            log.warning("Trước khi giữ chỗ trang không còn đúng chuyến, tìm lại %s %s %s", route, date, hour)
            page, ok = self._open_trip(ctx, route, date, hour)
            data = page.evaluate(_READ_JS) or {}
            match = [s for s in data.get("seats") or [] if s["code"].upper() == seat.upper()]
            bad = trip_problem(page.evaluate(_TRIP_JS), route, date, hour)
            if not ok or bad or not match:
                raise VexereError(f"WRONG_TRIP: {bad or 'không mở lại được chuyến'}. Bot KHÔNG giữ chỗ trên chuyến này.")
            pos = match[0]["pos"]
            if not match[0]["free"]:
                raise VexereError(f"SEAT_TAKEN: giường {seat} vừa có người đặt.")
        # 1) bấm B giữ chỗ
        self._step = "bấm B giữ chỗ"
        li = page.locator(_seat_sel(pos)).first
        li.hover()
        li.locator('button[data-type="book"]').click(force=True)
        self._finish_book_popup(page, seat, info)
        page.wait_for_timeout(1500)
        self._step = "đọc lại sơ đồ sau khi bấm B"
        after = page.evaluate(_READ_JS) or {}
        now = [s for s in after.get("seats") or [] if s["code"].upper() == seat.upper()]
        if not now or now[0]["free"]:
            raise VexereError(f"Đã bấm B nhưng giường {seat} vẫn trống, chưa giữ được.")

        # 2) bấm U điền thông tin vé -> Cập nhật -> kiểm tra
        self._step = "sau khi bấm B, chuẩn bị bấm U"
        if self._adopt(page, now[0]["pos"], seat, info, allow_blank=True):
            return f"OK: đã giữ giường {seat}."
        raise VexereError(f"INFO_MISSING: đã giữ giường {seat} nhưng chưa điền được thông tin vé; nhân viên bấm U điền tay.")

    def _finish_book_popup(self, page, seat: str, info: dict) -> None:
        """Sau khi bấm B: có hộp hiện ra thì bấm Cập nhật để giữ chỗ (hộp đòi SĐT/tên thì điền rồi bấm lại).
        Không có hộp (B giữ chỗ ngay) thì thôi. Lỗi thì đóng hộp, để bước U lo phần thông tin."""
        popup = page.locator("#update-popup")
        try:
            popup.wait_for(state="visible", timeout=3000)
        except Exception:
            return  # Vexere giữ chỗ ngay khi bấm B (ô giường hiện "B: <tài khoản>"), không có hộp
        try:
            picked = popup.locator("#seat-no").inner_text(timeout=5000).replace("\n", " ")
            if seat.upper() not in picked.upper().split():
                raise VexereError(f"Hộp giữ chỗ chọn nhầm giường ({picked}).")
            self._click_update(popup)
            try:
                popup.wait_for(state="hidden", timeout=6000)
                return
            except Exception:
                pass
            log.info("Hộp B chưa đóng, điền thông tin rồi bấm lại")
            self._fill_customer(page, popup, info)
            self._click_update(popup)
            popup.wait_for(state="hidden", timeout=15000)
        except VexereError:
            self._close_popup(page)
            raise
        except Exception as e:
            log.warning("Hộp B giường %s lỗi: %s -> đóng, sang bước U", seat, e)
            self._close_popup(page)

    @staticmethod
    def _click_update(popup) -> None:
        """Chỉ bấm đúng nút "Cập nhật" (hộp vé còn có Hủy vé, In vé, QR thanh toán... tuyệt đối không bấm)."""
        btn = popup.locator("button.btn-update", has_text="Cập nhật")
        if not btn.count():
            btn = popup.locator("button", has_text=re.compile(r"^\s*Cập nhật\s*$"))
        if btn.count() != 1:
            raise VexereError("Không tìm thấy đúng 1 nút Cập nhật trong hộp vé.")
        text = btn.inner_text().strip().lower()
        if any(w in text for w in ("hủy", "huỷ", "in vé", "qr", "xóa", "xoá")):
            raise VexereError(f"Nút bấm không phải Cập nhật ({text}).")
        btn.click()

    @staticmethod
    def _fill_pickup(page, popup, pickup: str) -> None:
        """Điền ô "Đón" (input name=PickupInfo; không có thì tìm theo nhãn "Đón"). Không được thì bỏ qua (đã có ở ghi chú)."""
        if not pickup:
            return
        try:
            box = popup.locator('input[name="PickupInfo"]').first
            if box.count() and box.is_visible() and not box.input_value().strip():
                box.click()
                box.fill(pickup)
                box.dispatch_event("change")
                page.keyboard.press("Escape")  # đóng gợi ý điểm đón nếu có, giữ chữ đã gõ
                return
        except Exception as e:
            log.info("Ô PickupInfo: %s", e)
        try:
            ok = popup.evaluate("""(root, v) => {
              const lab = [...root.querySelectorAll('label, td, div, span')]
                .find(e => e.children.length === 0 && e.textContent.trim().replace(/[*:]/g, '').trim() === 'Đón');
              if (!lab) return false;
              let box = lab.parentElement, inp = null;
              for (let i = 0; i < 3 && box && !inp; i++, box = box.parentElement)
                inp = [...box.querySelectorAll('input[type=text], input:not([type])')]
                  .find(x => !x.readOnly && !x.disabled && x.offsetParent && x.compareDocumentPosition(lab) & 2);
              if (!inp || inp.value.trim()) return !!inp;
              inp.focus(); inp.value = v;
              ['input', 'change', 'blur'].forEach(t => inp.dispatchEvent(new Event(t, {bubbles: true})));
              return true;
            }""", pickup)
            if not ok:
                log.info("Không thấy ô Đón trong hộp vé, điểm đón chỉ ghi ở ghi chú")
        except Exception as e:
            log.info("Không điền được ô Đón: %s", e)

    @staticmethod
    def _close_popup(page) -> None:
        popup = page.locator("#update-popup")
        try:
            if popup.is_visible():
                popup.locator("button.btn-close").click(timeout=3000)
                popup.wait_for(state="hidden", timeout=5000)
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass

    @staticmethod
    def _type(page, box, value: str) -> None:
        """Gõ như người dùng (ô của Vexere có gợi ý/tìm khách theo SĐT, fill thẳng đôi khi không ăn)."""
        box.click()
        box.fill("")
        box.press_sequentially(value, delay=40)
        box.dispatch_event("change")
        page.wait_for_timeout(300)

    def _fill_customer(self, page, popup, info: dict) -> None:
        phone = popup.locator('input[name="PhoneNumbers"]').first
        self._type(page, phone, info["phone"])
        phone.press("Tab")
        page.wait_for_timeout(1500)  # Vexere tìm khách cũ theo SĐT và có thể tự điền tên => điền đè sau
        for ac in page.locator(".ui-autocomplete, .tt-menu, .autocomplete-suggestions").all():
            try:
                if ac.is_visible():
                    page.keyboard.press("Escape")
            except Exception:
                pass
        name = popup.locator('input[name="FullName"]').first
        self._type(page, name, info["name"])
        if info.get("birth_year"):
            try:
                self._type(page, popup.locator('input[name="CustomerBirthday"]').first, info["birth_year"])
            except Exception:
                log.warning("Không điền được năm sinh")
        self._fill_pickup(page, popup, info.get("pickup", ""))
        if info.get("note"):  # lúc giữ chỗ không ghi chú; chỉ ghi "MB <giờ ngày CK>" khi khách đã chuyển khoản
            note = popup.locator('textarea[name="Note"]').first
            old = note.input_value().strip()
            note.fill(f"{old} {info['note']}".strip()[:250] if old and info["note"] not in old else info["note"][:250])
            note.dispatch_event("change")
        got_phone = re.sub(r"\D", "", phone.input_value())
        got_name = name.input_value().strip().upper()
        if got_phone[-9:] != info["phone"][-9:] or not got_name:
            # thử cách khác: gán giá trị bằng JS + bắn sự kiện cho giao diện nhận
            for sel, val in (('input[name="PhoneNumbers"]', info["phone"]), ('input[name="FullName"]', info["name"])):
                popup.locator(sel).first.evaluate(
                    "(el, v) => { el.value = v; ['input','change','blur'].forEach(t => "
                    "el.dispatchEvent(new Event(t, {bubbles: true}))); }", val)
            page.wait_for_timeout(300)

    def _adopt(self, page, pos: str, seat: str, info: dict, allow_blank: bool) -> bool:
        """Bấm U vào vé đang có ở giường. Vé của đúng SĐT khách, hoặc vé trống do bot giữ dở
        (ghi chú có 'BOT giữ chỗ' / allow_blank vừa bấm B) -> điền thông tin + Cập nhật. Vé người khác: không đụng."""
        self._step = "bấm U mở hộp vé"
        popup = self._open_u(page, pos)
        saved = False
        try:
            self._step = "đọc mã giường trong hộp vé"
            picked = popup.locator("#seat-no").inner_text(timeout=5000).replace("\n", " ")
            if seat.upper() not in picked.upper().replace(",", " ").split():
                raise VexereError(f"Hộp vé mở nhầm giường ({picked}), cần {seat}.")
            li = page.locator(_seat_sel(pos)).first
            got = re.sub(r"\D", "", popup.locator('input[name="PhoneNumbers"]').first.input_value())
            note = popup.locator('textarea[name="Note"]').first.input_value()
            try:
                who = (li.inner_text(timeout=2000) + " " + popup.inner_text(timeout=2000)).lower()
            except Exception:
                who = ""
            m = re.search(r"\bb:\s*([\w.@-]+)", who)  # ô giường ghi "B: <tài khoản đã bấm B>"
            by_bot = bool(m) and m.group(1) == BOT_USER
            if m and not by_bot and not got and not allow_blank:
                log.info("Giường %s do %s giữ (không phải bot), không sửa", seat, m.group(1))
            mine = (got and got[-9:] == info["phone"][-9:]) or (
                not got and (allow_blank or by_bot or "BOT giữ chỗ" in note))
            if not mine:
                return False
            self._step = "điền SĐT, tên, năm sinh, điểm đón"
            self._fill_customer(page, popup, info)
            self._step = "bấm Cập nhật"
            self._click_update(popup)
            self._step = "chờ hộp vé đóng sau Cập nhật"
            popup.wait_for(state="hidden", timeout=15000)
            saved = True
        finally:
            if not saved:
                try:
                    popup.locator("button.btn-close").click(timeout=3000)
                    popup.wait_for(state="hidden", timeout=5000)
                except Exception:
                    pass
        page.wait_for_timeout(1500)
        self._step = "bấm U kiểm tra vé đã lưu"
        return not self._check_saved(page, pos, info, fix=True) or not self._check_saved(page, pos, info, fix=False)

    def _open_u(self, page, pos: str):
        """Bấm nút U của đúng ô giường, chờ hộp vé hiện. Vexere có khi hiện U trong ô, có khi hiện thanh nổi
        "U M X" khi rê chuột => thử lần lượt: U trong ô (bấm thật) -> U nổi gần ô nhất -> bấm bằng JS."""
        li = page.locator(_seat_sel(pos)).first
        li.scroll_into_view_if_needed(timeout=5000)
        popup = page.locator("#update-popup")

        def opened(t=6000):
            try:
                popup.wait_for(state="visible", timeout=t)
                return True
            except Exception:
                return False

        li.hover()
        page.wait_for_timeout(400)
        inner = li.locator('button[data-type="update"]').first
        try:
            if inner.is_visible():
                inner.click(timeout=4000)
                if opened():
                    return popup
        except Exception as e:
            log.info("Bấm U trong ô chưa được: %s", str(e).split("\n")[0][:120])
        # thanh U M X nổi: lấy nút U đang hiện, nằm trong ô hoặc gần ô nhất, không thuộc ô giường khác
        li.hover()
        page.wait_for_timeout(400)
        pt = page.evaluate("""(pos) => {
          const li = (document.querySelector(`.vbooking-sheet li.seat[data-position="${pos}"]`) || document.querySelector(`[data-bot-pos="${pos}"]`));
          if (!li) return null;
          const r = li.getBoundingClientRect(), cx = r.x + r.width / 2, cy = r.y + r.height / 2;
          let best = null, bd = 1e9;
          for (const b of document.querySelectorAll('[data-type="update"]')) {
            const q = b.getBoundingClientRect();
            if (!q.width || !q.height || getComputedStyle(b).visibility === 'hidden') continue;
            const host = b.closest('li.seat');
            if (host && host !== li) continue;
            const d = Math.hypot(q.x + q.width / 2 - cx, q.y + q.height / 2 - cy);
            if (d < bd) { bd = d; best = {x: q.x + q.width / 2, y: q.y + q.height / 2}; }
          }
          return best;
        }""", pos)
        if pt:
            page.mouse.move(pt["x"], pt["y"])
            page.mouse.click(pt["x"], pt["y"])
            if opened():
                return popup
        log.info("Bấm U bằng chuột chưa mở được hộp vé, thử bấm bằng JS")
        inner.evaluate("b => b.click()")
        if opened(8000):
            return popup
        try:  # lưu khung ô giường (đã che số) để chỉnh bot
            html = li.evaluate("e => e.outerHTML")
            html = re.sub(r"\d{6,}", lambda m: "9" * len(m.group()), html)
            (config.ROOT / "data" / "vexere_loi_o_giuong.html").write_text(html[:20000], encoding="utf-8")
        except Exception:
            pass
        raise VexereError("bấm U nhưng hộp vé không hiện")

    def _check_saved(self, page, pos: str, info: dict, fix: bool) -> str:
        """Mở vé ở giường vừa giữ, đọc SĐT + họ tên. Trả về phần còn thiếu ('' nếu đủ). fix: thiếu thì điền lại + lưu."""
        popup = self._open_u(page, pos)
        saved = False
        try:
            got_phone = re.sub(r"\D", "", popup.locator('input[name="PhoneNumbers"]').first.input_value())
            got_name = popup.locator('input[name="FullName"]').first.input_value().strip()
            missing = ", ".join(x for x, ok in (("SĐT", got_phone[-9:] == info["phone"][-9:]),
                                                ("họ tên", bool(got_name))) if not ok)
            if missing and fix:
                log.warning("Vé chưa có %s, điền lại", missing)
                self._fill_customer(page, popup, info)
                self._click_update(popup)
                popup.wait_for(state="hidden", timeout=15000)
                saved = True
            return missing
        finally:
            if not saved:
                try:
                    popup.locator("button.btn-close").click(timeout=3000)
                    popup.wait_for(state="hidden", timeout=5000)
                except Exception:
                    pass

    # ---------------- Dời vé bằng nút M (chỉ khi chính chủ vé yêu cầu) ----------------
    @staticmethod
    def _seat_pos(page, seat: str) -> tuple[str, bool]:
        data = page.evaluate(_READ_JS) or {}
        for x in data.get("seats") or []:
            if x["code"].upper() == seat.upper():
                return x["pos"], x["free"]
        raise VexereError(f"SEAT_NOT_FOUND: không thấy giường {seat} trên sơ đồ.")

    def _click_seat_button(self, page, pos: str, dtype: str) -> None:
        """Bấm nút M/U... của đúng ô giường: nút trong ô, hoặc thanh nổi gần ô nhất (không thuộc ô khác)."""
        li = page.locator(_seat_sel(pos)).first
        li.scroll_into_view_if_needed(timeout=5000)
        li.hover()
        page.wait_for_timeout(400)
        inner = li.locator(f'button[data-type="{dtype}"]').first
        try:
            if inner.is_visible():
                inner.click(timeout=4000)
                return
        except Exception:
            pass
        pt = page.evaluate("""([pos, dtype]) => {
          const li = (document.querySelector(`.vbooking-sheet li.seat[data-position="${pos}"]`) || document.querySelector(`[data-bot-pos="${pos}"]`));
          if (!li) return null;
          const r = li.getBoundingClientRect(), cx = r.x + r.width / 2, cy = r.y + r.height / 2;
          let best = null, bd = 1e9;
          for (const b of document.querySelectorAll(`[data-type="${dtype}"]`)) {
            const q = b.getBoundingClientRect();
            if (!q.width || !q.height || getComputedStyle(b).visibility === 'hidden') continue;
            const host = b.closest('li.seat');
            if (host && host !== li) continue;
            const d = Math.hypot(q.x + q.width / 2 - cx, q.y + q.height / 2 - cy);
            if (d < bd) { bd = d; best = {x: q.x + q.width / 2, y: q.y + q.height / 2}; }
          }
          return best;
        }""", [pos, dtype])
        if pt:
            page.mouse.move(pt["x"], pt["y"])
            page.mouse.click(pt["x"], pt["y"])
            return
        inner.evaluate("b => b.click()")

    def _ticket_phone(self, page, pos: str, seat: str) -> str:
        """Mở U đọc SĐT trên vé rồi ĐÓNG (không sửa gì)."""
        popup = self._open_u(page, pos)
        try:
            picked = popup.locator("#seat-no").inner_text(timeout=5000).replace("\n", " ")
            if seat.upper() not in picked.upper().replace(",", " ").split():
                raise VexereError(f"Hộp vé mở nhầm giường ({picked}), cần {seat}.")
            return re.sub(r"\D", "", popup.locator('input[name="PhoneNumbers"]').first.input_value())
        finally:
            try:
                popup.locator("button.btn-close").click(timeout=3000)
                popup.wait_for(state="hidden", timeout=5000)
            except Exception:
                page.keyboard.press("Escape")

    def _confirm_move_dialog(self, page) -> bool:
        """Hộp hỏi xác nhận di chuyển (nếu Vexere hiện): chỉ bấm nút đồng ý/di chuyển, KHÔNG bấm hủy/in/QR."""
        for _ in range(10):
            btns = page.locator('.modal button, [role="dialog"] button, .swal2-popup button, .confirm button, '
                                '.bootbox button, .ui-dialog button, .popover button')
            for i in range(btns.count()):
                b = btns.nth(i)
                try:
                    if not b.is_visible():
                        continue
                    t = (b.inner_text(timeout=1000) or "").strip().lower()
                except Exception:
                    continue
                if any(w in t for w in ("hủy", "huỷ", "in vé", "qr", "xóa", "xoá", "đóng", "không", "tự động")):
                    continue
                if any(w in t for w in ("di chuyển", "chuyển", "đồng ý", "ok", "xác nhận", "có")):
                    b.click(timeout=3000)
                    return True
            page.wait_for_timeout(500)
        return False

    @staticmethod
    def _cancel_move(page) -> None:
        """Thoát chế độ đang chuyển: nút Huỷ NẰM TRONG khung 'Đang chuyển' (chỉ huỷ việc chuyển, không huỷ vé)."""
        try:
            box = page.locator("div", has_text=re.compile(r"Đang chuyển")).filter(has=page.locator("button")).last
            btn = box.locator("button", has_text=re.compile(r"^\s*Hu[ỷỷ]\s*$")).first
            if box.is_visible() and btn.is_visible():
                btn.click(timeout=3000)
        except Exception:
            log.warning("Không thoát được chế độ Đang chuyển")

    def _move(self, ctx, old: dict, new: dict, phone: str) -> str:
        """Bọc _move_steps: lỗi thì ghi BƯỚC + chụp data/vexere_loi_doi_ve.png để chỉnh."""
        self._step = "mở chuyến cũ"
        try:
            out = self._move_steps(ctx, old, new, phone)
            log.info("Dời vé %s -> %s xong", old["seat"], new["seat"])
            return out
        except Exception as e:
            page = ctx.pages[0] if ctx.pages else None
            if page is not None:
                try:
                    page.screenshot(path=str(config.ROOT / "data" / "vexere_loi_doi_ve.png"))
                except Exception:
                    pass
            msg = str(e).split("\n")[0][:220]
            log.warning("Dời vé lỗi ở bước [%s]: %s", self._step, msg)
            if isinstance(e, VexereError) and re.match(r"(SEAT_TAKEN|SEAT_NOT_FOUND|NEED_LOGIN|NOT_OWNER)", msg):
                raise
            raise VexereError(f"lỗi ở bước [{self._step}]: {msg}") from e

    def _move_steps(self, ctx, old: dict, new: dict, phone: str) -> str:
        # 1. vé cũ: đúng giường, đúng chủ (SĐT khách) mới được dời
        page, ok = self._open_trip(ctx, old["route"], old["date"], old["hour"])
        if not ok:
            raise VexereError("Không mở được chuyến cũ.")
        self._step = "tìm giường cũ"
        pos, free = self._seat_pos(page, old["seat"])
        if free:
            raise VexereError(f"SEAT_NOT_FOUND: giường {old['seat']} chuyến cũ đang trống, không có vé để dời.")
        self._step = "bấm U kiểm tra chủ vé"
        got = self._ticket_phone(page, pos, old["seat"])
        if got[-9:] != phone[-9:]:
            raise VexereError("NOT_OWNER: vé ở giường này không phải của SĐT khách, không dời.")
        # 2. giường mới còn trống (xem trước, chưa đụng gì)
        same_trip = (old["route"], old["date"], old["hour"]) == (new["route"], new["date"], new["hour"])
        if not same_trip:
            self._step = "xem giường mới còn trống"
            page2, ok = self._open_trip(ctx, new["route"], new["date"], new["hour"])
            if not ok:
                raise VexereError("Không mở được chuyến mới.")
            if not self._seat_pos(page2, new["seat"])[1]:
                raise VexereError(f"SEAT_TAKEN: giường {new['seat']} chuyến mới đã có người.")
            page, _ = self._open_trip(ctx, old["route"], old["date"], old["hour"])
            pos, _ = self._seat_pos(page, old["seat"])
        # 3. bấm M ở vé cũ => hiện khung "Đang chuyển 1 vé <giường> (<TÊN> - <SĐT>)" + nút Huỷ (huỷ việc chuyển)
        self._step = "bấm M ở vé cũ"
        self._click_seat_button(page, pos, "move")
        panel = page.locator("div", has_text=re.compile(r"Đang chuyển")).filter(
            has=page.locator("button")).last
        try:
            panel.wait_for(state="visible", timeout=8000)
        except Exception:
            raise VexereError("bấm M nhưng không thấy khung 'Đang chuyển' hiện ra")
        try:
            # 4. sang chuyến mới NGAY TRÊN TRANG (đổi #t=&d=&h=, không tải lại trang để giữ trạng thái đang chuyển)
            if not same_trip:
                self._step = "đổi sang chuyến mới (giữ khung Đang chuyển)"
                want = trip_url(ROUTES[new["route"]], new["date"], new["hour"]).split("#", 1)[1]
                page.evaluate("(h) => { location.hash = h; }", want)
                page.wait_for_function(
                    """([d, h]) => { const t = document.body.innerText; return t.includes(d) && t.includes(h); }""",
                    arg=[new["date"], new["hour"]], timeout=20000)
                page.wait_for_timeout(2500)  # chờ sơ đồ chuyến mới vẽ xong
                if not panel.is_visible():
                    raise VexereError("đổi chuyến xong thì khung 'Đang chuyển' biến mất")
            # 5. bấm giường mới (KHÔNG bấm 'Tự động chuyển' vì Vexere tự chọn giường)
            self._step = "bấm giường mới"
            npos, free = self._seat_pos(page, new["seat"])
            if not free:
                raise VexereError(f"SEAT_TAKEN: giường {new['seat']} chuyến mới đã có người.")
            page.locator(_seat_sel(npos)).first.click(timeout=5000)
            page.wait_for_timeout(1200)
            self._step = "xác nhận di chuyển"
            self._confirm_move_dialog(page)
            page.wait_for_timeout(2500)
        except Exception:
            self._cancel_move(page)
            raise
        if panel.is_visible():  # còn khung Đang chuyển => chưa chuyển được
            try:
                page.screenshot(path=str(config.ROOT / "data" / "vexere_sau_khi_bam_giuong_moi.png"))
            except Exception:
                pass
            self._cancel_move(page)
            raise VexereError("đã bấm giường mới nhưng khung 'Đang chuyển' vẫn còn (vé chưa chuyển)")
        # 5. kiểm tra: giường mới có vé đúng SĐT
        self._step = "kiểm tra vé ở giường mới"
        page, _ = self._open_trip(ctx, new["route"], new["date"], new["hour"])
        npos, free = self._seat_pos(page, new["seat"])
        if free or self._ticket_phone(page, npos, new["seat"])[-9:] != phone[-9:]:
            raise VexereError("Bấm M xong nhưng giường mới chưa có vé của khách (Vexere có thể cần thao tác khác).")
        self._step = "kiểm tra giường cũ đã trống"
        page, _ = self._open_trip(ctx, old["route"], old["date"], old["hour"])
        if not self._seat_pos(page, old["seat"])[1]:
            log.warning("Đã có vé ở giường mới nhưng giường cũ %s vẫn chưa trống", old["seat"])
            return "MOVED_CHECK_OLD"
        return "MOVED"

    def _note(self, ctx, route: str, date: str, hour: str, seat: str, text: str, phone: str) -> str:
        """Thêm ghi chú (MB_giờ ngày) vào vé đang có ở giường: bấm U -> nối vào ô Ghi chú -> Cập nhật."""
        page, ok = self._open_trip(ctx, route, date, hour)
        data = page.evaluate(_READ_JS) or {}
        match = [s for s in data.get("seats") or [] if s["code"].upper() == seat.upper()]
        if not ok or not match:
            raise VexereError(f"Không thấy giường {seat} chuyến {hour} ngày {date}.")
        if match[0]["free"]:
            raise VexereError(f"Giường {seat} đang TRỐNG trên Vexere (chưa có vé để ghi chú).")
        li = page.locator(_seat_sel(match[0]["pos"])).first
        li.hover()
        li.locator('button[data-type="update"]').first.click(force=True)
        popup = page.locator("#update-popup")
        popup.wait_for(state="visible", timeout=15000)
        opened = True
        try:
            picked = popup.locator("#seat-no").inner_text(timeout=5000).replace("\n", " ")
            if seat.upper() not in picked.upper().split():
                raise VexereError(f"Mở nhầm vé ({picked}).")
            got = re.sub(r"\D", "", popup.locator('input[name="PhoneNumbers"]').input_value())
            if phone and got and got[-9:] != phone[-9:]:
                raise VexereError(f"SĐT trên vé giường {seat} khác SĐT khách, KHÔNG ghi chú.")
            box = popup.locator('textarea[name="Note"]')
            old = box.input_value().strip()
            if text in old:
                popup.locator("button.btn-close").click(timeout=3000)
                opened = False
                return f"OK: vé giường {seat} đã có ghi chú {text}."
            box.fill(f"{old} {text}".strip()[:250])
            self._click_update(popup)
            popup.wait_for(state="hidden", timeout=15000)
            opened = False
        finally:
            if opened:
                try:
                    popup.locator("button.btn-close").click(timeout=3000)
                except Exception:
                    pass
        return f"OK: đã ghi {text} vào vé giường {seat}."


_worker = _Worker()


MAX_HOLD_SEATS = 4


def auto_hold_enabled() -> bool:
    return enabled() and config._get("VEXERE_AUTO_HOLD", "0") == "1"


def hold_seats(route: str, date: str, hour: str, seats: list[str], name: str, phone: str,
               birth_year: str = "", pickup: str = "", channel: str = "",
               price: str = "", passengers: list[dict] | None = None,
               double_room: bool = False) -> tuple[list[str], list[str]]:
    """Giữ từng giường trên Vexere. Trả về (giường đã giữ, lỗi). KHÔNG thanh toán, KHÔNG xuất vé.
    passengers: [{name, birth_year}] theo thứ tự giường; phòng đôi VIP: 1 phòng cho 2 người liên tiếp."""
    if not auto_hold_enabled():
        return [], ["chưa bật tự giữ chỗ (VEXERE_AUTO_HOLD)"]
    route = fix_route(route, hour)
    hour = fix_hour(route, hour)
    if route not in ROUTES:
        return [], [f"chưa khai mã tuyến {route}"]
    phone = re.sub(r"\D", "", phone or "")
    if not re.fullmatch(r"0\d{9}", phone) or not (name or "").strip():
        return [], ["thiếu họ tên hoặc SĐT hợp lệ"]
    seats = [s.strip().upper() for s in seats if s.strip()]
    bad = [x for x in seats if x.replace(" ", "") in BLOCKED_SEATS]
    if bad:
        return [], [f"{x}: NOT_FOR_SALE: {x} không bán, mời khách chọn giường khác." for x in bad]
    if not seats:
        return [], ["khách chưa chọn giường"]
    if len(seats) > MAX_HOLD_SEATS:
        return [], [f"quá {MAX_HOLD_SEATS} giường, để nhân viên xử lý"]
    try:
        date, hour = normalize_date(date), normalize_hour(hour)
    except VexereError as e:
        return [], [str(e)]
    people = [p for p in (passengers or []) if (p.get("name") or "").strip()] or \
        [{"name": name, "birth_year": birth_year or ""}]
    per = 2 if double_room else 1
    held, errors = [], []
    for i, seat in enumerate(seats):
        group = people[i * per:(i + 1) * per] or people[:1]
        first = group[0]
        extra = "; ".join(f"{p['name'].strip().upper()} ({p.get('birth_year', '')})".replace(" ()", "")
                          for p in group[1:])
        info = {"phone": phone, "name": first["name"].strip().upper(),
                "birth_year": (first.get("birth_year") or "").strip(), "pickup": (pickup or "").strip()[:120],
                "note": (f"Phòng đôi, người 2: {extra}" if extra else "")[:250]}
        try:
            try:
                _worker.hold(route, date, hour, seat, info)
            except VexereError as e:
                # lỗi xảy ra TRƯỚC khi bấm giữ (chưa mở được đúng chuyến / trang chưa tải / trình duyệt lỗi) => thử lại 1 lần
                if not str(e).startswith(_RETRY_ERRORS):
                    raise
                log.warning("Giữ giường %s lỗi (%s), thử lại 1 lần", seat, str(e)[:80])
                _worker.hold(route, date, hour, seat, info)
            held.append(seat)
            log.info("Đã giữ giường %s %s %s %s cho %s", seat, route, date, hour, phone[:4] + "xxx")
        except VexereError as e:
            if str(e).startswith("INFO_MISSING"):  # đã giữ được giường, chỉ thiếu thông tin trên vé
                log.warning("%s", e)
                held.append(seat)
                errors.append(f"{seat}: {e}")
                continue
            log.warning("Không giữ được giường %s: %s", seat, e)
            errors.append(f"{seat}: {e}")
            if str(e).startswith("NEED_LOGIN"):
                _alert_login()
                break
    return held, errors


_RETRY_ERRORS = ("WRONG_TRIP", "PAGE_NOT_LOADED", "Vexere phản hồi quá lâu", "Lỗi Vexere")
SEAT_RE = re.compile(r"\b(VIP\s?\d{1,2}|[A-D]\d{1,2})\b", re.IGNORECASE)


def route_name(route: str, vehicle: str = "") -> str:
    """'Sài Gòn → Nha Trang' + 'Xe VIP...' -> tên tuyến trên Vexere."""
    if route in ROUTES:
        return route
    t = (route or "").lower()
    pos = {}
    for key, words in (("sg", ("sài gòn", "sai gon", "sg", "hcm", "hồ chí minh")),
                       ("nt", ("nha trang", "ninh hòa", "ninh diêm", "ninh hoa", "ninh diem", "nt")),
                       ("vt", ("vũng tàu", "vung tau", "vt"))):
        hits = [t.find(w) for w in words if t.find(w) >= 0]
        if hits:
            pos[key] = min(hits)
    order = sorted(pos, key=pos.get)
    if len(order) < 2:
        return ""
    names = {"sg": "Sài Gòn", "nt": "Nha Trang", "vt": "Vũng Tàu"}
    name = f"{names[order[0]]} - {names[order[1]]}"
    if "vt" in order or "vip" in (vehicle or "").lower() or "vip" in t:
        name += " (VIP)"
    return name if name in ROUTES else ""


def ticket_target(details: dict) -> dict | None:
    """Từ phiếu đặt vé/giữ chỗ trên trang điều hành -> {route, date, hour, seats, phone} để tìm vé trên Vexere."""
    if not details:
        return None
    v = details.get("vexere") or {}
    route = v.get("route") or route_name(details.get("route", ""), details.get("vehicle_type", ""))
    seats_src = " ".join(v.get("seats") or []) or f"{details.get('vexere_hold', '')} {details.get('rooms', '')}"
    seats = list(dict.fromkeys(m.upper().replace(" ", "") for m in SEAT_RE.findall(seats_src)))
    try:
        date = normalize_date(v.get("date") or details.get("travel_date", ""))
        hour = normalize_hour(v.get("hour") or details.get("departure_time", ""))
    except VexereError:
        return None
    if not (route and seats):
        return None
    return {"route": route, "date": date, "hour": hour, "seats": seats,
            "phone": re.sub(r"\D", "", details.get("customer_phone", ""))}


BASE_URL = "https://nhaxe.vexere.com/"

# Đánh dấu ô tìm kiếm SĐT / mã vé (ưu tiên ô trên thanh đầu trang)
_FIND_SEARCH_JS = r"""() => {
  const ok = el => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
                     return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && !el.disabled; };
  const label = el => [el.placeholder, el.getAttribute('aria-label'), el.name, el.id, el.title, el.className]
                      .filter(Boolean).join(' ').toLowerCase();
  const inputs = [...document.querySelectorAll('input[type=text], input[type=search], input:not([type])')].filter(ok);
  const want = /(sđt|sdt|điện thoại|dien thoai|phone|mã vé|ma ve|tìm|tim kiem|search)/;
  const head = document.querySelector('#bms-header');
  const pick = inputs.find(el => head && head.contains(el) && want.test(label(el)))
            || inputs.find(el => want.test(label(el)))
            || inputs.find(el => head && head.contains(el));
  if (!pick) return false;
  pick.setAttribute('data-bot-search', '1');
  return true;
}"""

# Các thẻ vé trong kết quả: phần tử nhỏ nhất chứa SĐT + giờ + ngày
_TICKET_CARDS_JS = r"""(phone) => {
  const tail = phone.slice(-9);
  const has = el => { const t = el.innerText || ''; return t.replace(/\D/g, '').includes(tail)
                      && /\d{1,2}:\d{2}/.test(t) && /\d{1,2}\/\d{1,2}\/\d{4}/.test(t); };
  const all = [...document.querySelectorAll('body *')].filter(el => el.offsetParent !== null && has(el));
  const cards = all.filter(el => ![...el.children].some(c => has(c)));
  return [...new Set(cards.map(el => el.innerText.trim()))].slice(0, 100);
}"""


def parse_ticket_cards(cards: list[str], today: dt.date | None = None) -> dict:
    """Đếm từ các thẻ vé: lượt đã đi (vé không hủy, ngày đi đã qua), lần hủy, vé sắp đi."""
    today = today or dt.date.today()
    trips = cancels = upcoming = 0
    for text in cards:
        low = text.lower()
        if "đã hủy" in low or "đã huỷ" in low or "da huy" in low:
            cancels += 1
            continue
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
        try:
            day = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else today
        except ValueError:
            day = today
        if day <= today:
            trips += 1
        else:
            upcoming += 1
    return {"trips": trips, "cancels": cancels, "upcoming": upcoming, "source": "Vexere",
            "cards": [re.sub(r"\s*\n\s*", " | ", c)[:300] for c in cards[:12]]}


def _set_remembered_route(page, route: str) -> int:
    """Trang Vexere nhớ "tuyến đang xem" trong bộ nhớ trình duyệt và bỏ qua mã tuyến trên địa chỉ => ghi mã tuyến
    cần mở vào đó. Trả về số mục đã đổi (0 nếu trang chưa ở Vexere hoặc không có gì để đổi)."""
    if "vexere.com" not in (page.url or ""):
        return 0
    try:
        return page.evaluate("""([want, ids]) => { let n = 0;
            for (const st of [localStorage, sessionStorage]) {
              for (let i = 0; i < st.length; i++) { const k = st.key(i); const v = st.getItem(k) || '';
                if (v.length > 20000) continue;
                let nv = v;
                for (const id of ids) if (id !== want) nv = nv.replace(new RegExp('(^|[^0-9])' + id + '(?![0-9])', 'g'), '$1' + want);
                if (nv !== v) { st.setItem(k, nv); n++; } } }
            return n; }""", [str(ROUTES[route]), [str(v) for v in ROUTES.values()]]) or 0
    except Exception:
        log.exception("Không đổi được tuyến đang nhớ của trang Vexere")
        return 0


def _retry_trip(page, how: str, route: str, date: str, hour: str) -> str:
    """Mở lại đúng chuyến. Trả về lỗi còn lại ('' = đã đúng chuyến)."""
    url = trip_url(ROUTES[route], date, hour)
    want = url.split("#", 1)[1]
    try:
        if how == "hash":
            page.evaluate("h => { location.hash = ''; setTimeout(() => { location.hash = h; }, 300); }", want)
        elif how == "storage":
            # trang nhớ "tuyến đang xem" trong bộ nhớ trình duyệt và bỏ qua tuyến trên địa chỉ => đổi mã tuyến cũ
            # trong bộ nhớ sang tuyến cần mở rồi tải lại trang
            n = _set_remembered_route(page, route)
            log.info("Đổi tuyến đang nhớ trong %s mục bộ nhớ trang Vexere", n)
            page.goto("about:blank")
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
        else:
            page.goto("about:blank")
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:  # trang tự đổi về tuyến mặc định khi vừa tải => đặt lại địa chỉ sau khi trang tải xong
                page.wait_for_selector(".vbooking-sheet li.seat, .vbooking-sheet [data-position], "
                                       ".vbooking-sheet .seat-code", timeout=20000)
            except Exception:
                pass
            if want not in page.url:
                page.evaluate("h => { location.hash = h; }", want)
        page.wait_for_function(
            "([r, d, h]) => { const t = document.body.innerText || ''; "
            "return t.includes('• ' + r + ' •') && t.includes(d) && t.includes(h); }",
            arg=[route, date, hour], timeout=15000)
        page.wait_for_timeout(1500)
    except Exception:
        pass
    try:
        return trip_problem(page.evaluate(_TRIP_JS), route, date, hour)
    except Exception as e:
        return f"không đọc được chuyến trên trang ({e})"


def _dump_storage(page, why: str) -> None:
    """Ghi TÊN các mục trang Vexere tự nhớ (localStorage/sessionStorage) có chứa mã tuyến, để tìm vì sao trang tự
    mở tuyến mặc định. Không ghi nội dung (có thể chứa phiên đăng nhập)."""
    try:
        info = page.evaluate("""ids => { const out = [];
            for (const [name, st] of [['local', localStorage], ['session', sessionStorage]]) {
              for (let i = 0; i < st.length; i++) { const k = st.key(i); const v = st.getItem(k) || '';
                const hit = ids.filter(id => v.includes(id));
                out.push(name + ': ' + k + ' (' + v.length + ' ký tự)' + (hit.length ? ' CÓ mã tuyến ' + hit.join(',') : '')); } }
            return out; }""", [str(v) for v in ROUTES.values()])
        (config.ROOT / "data" / f"vexere_bo_nho_{why}.txt").write_text(
            f"url: {page.url}\n" + "\n".join(info or []), encoding="utf-8")
    except Exception:
        log.exception("Không lưu được bộ nhớ trang Vexere")


def _dump_page(page, why: str) -> None:
    """Lưu cấu trúc trang (đã che SĐT/tên) để chỉnh bot khi Vexere đổi giao diện."""
    try:
        from .zalo_export import mask
        text = mask(page.evaluate("document.body.innerText") or "")
        text = re.sub(r"\d{5,}", lambda m: "9" * len(m.group()), text)
        (config.ROOT / "data" / f"vexere_tra_sdt_{why}.txt").write_text(text[:20000], encoding="utf-8")
    except Exception:
        log.exception("Không lưu được trang Vexere")


def customer_lookup(phone: str) -> dict | None:
    """Tra lịch sử vé của SĐT trên Vexere. None nếu không tra được."""
    if not enabled():
        return None
    try:
        return _worker.lookup(phone)
    except VexereError as e:
        log.warning("Không tra được SĐT trên Vexere: %s", e)
        if str(e).startswith("NEED_LOGIN"):
            _alert_login()
        return None


def write_note(target: dict, text: str) -> tuple[list[str], list[str]]:
    """Ghi chú text vào vé từng giường. Trả về (giường đã ghi, lỗi)."""
    done, errors = [], []
    for seat in target["seats"]:
        try:
            _worker.note(target["route"], target["date"], target["hour"], seat, text, target.get("phone", ""))
            done.append(seat)
        except VexereError as e:
            errors.append(f"{seat}: {e}")
            if str(e).startswith("NEED_LOGIN"):
                _alert_login()
                break
    return done, errors


def auto_move_enabled() -> bool:
    """Bot tự dời vé bằng nút M (bật VEXERE_AUTO_MOVE=1 sau khi đã chạy thử với vé thử)."""
    return auto_hold_enabled() and config._get("VEXERE_AUTO_MOVE", "0") == "1"


def move_ticket(old: dict, new: dict, phone: str) -> tuple[str, str]:
    """Dời 1 vé: old/new = {route, date, hour, seat}. Trả về (MOVED | MOVED_CHECK_OLD | ERROR, lời giải thích)."""
    if not auto_move_enabled():
        return "ERROR", "chưa bật tự dời vé (VEXERE_AUTO_MOVE)"
    for t in (old, new):
        if t["route"] not in ROUTES:
            return "ERROR", f"chưa khai mã tuyến {t['route']}"
    try:
        old = {**old, "date": normalize_date(old["date"]), "hour": normalize_hour(old["hour"]), "seat": old["seat"].upper()}
        new = {**new, "date": normalize_date(new["date"]), "hour": normalize_hour(new["hour"]), "seat": new["seat"].upper()}
        out = _worker.move(old, new, re.sub(r"\D", "", phone))
        return out, ""
    except VexereError as e:
        if str(e).startswith("NEED_LOGIN"):
            _alert_login()
        return "ERROR", str(e)


def shutdown() -> None:
    """Đóng trình duyệt (dùng cho công cụ chạy thử)."""
    alive = [t for t in _worker.threads if t and t.is_alive()]
    for _ in alive:
        _worker.q.put(None)
    for t in alive:
        t.join(timeout=10)


def diagnose(route: str, date: str, hour: str) -> dict:
    """Bot nhìn thấy gì khi mở chuyến (chỉ xem)."""
    route = fix_route(route, hour)
    out = _worker.diag(route, normalize_date(date), normalize_hour(hour))
    out["route"], out["route_id"] = route, ROUTES.get(route, "")
    return out


def check_seats(route: str, date: str, hour: str) -> tuple[str, list]:
    """(kết quả dạng chữ cho bot, danh sách ghế để vẽ ảnh – rỗng nếu không tra được)."""
    if not enabled():
        return "NOT_FOUND: chưa bật tra giường Vexere, nói khách điều hành sẽ kiểm tra chỗ.", []
    route = fix_route(route, hour)
    hour = fix_hour(route, hour)
    if route not in ROUTES:
        return f"NOT_FOUND: chưa khai mã tuyến '{route}' trên Vexere. Các tuyến tra được: {', '.join(ROUTES)}.", []
    try:
        try:
            text, seats = _worker.ask(route, normalize_date(date), normalize_hour(hour))
        except VexereError as e:
            if not str(e).startswith(_RETRY_ERRORS):
                raise
            log.warning("Tra giường lỗi (%s), thử lại 1 lần", str(e)[:80])
            text, seats = _worker.ask(route, normalize_date(date), normalize_hour(hour))
        if not seats and text.startswith(_RETRY_ERRORS):
            text, seats = _worker.ask(route, normalize_date(date), normalize_hour(hour))
        other = route.replace(" (VIP)", "") if "(VIP)" in route else f"{route} (VIP)"
        if not seats and text.startswith("NOT_FOUND") and other in ROUTES:
            # không có chuyến ở loại xe này => thử loại xe còn lại cùng chiều (giờ đó có thể là chuyến VIP/thường)
            t2, s2 = _worker.ask(other, normalize_date(date), normalize_hour(hour))
            if s2:
                return t2, s2
        if not seats:
            _auto_diag(route, date, hour, text)
        return text, seats
    except VexereError as e:
        log.warning("Không tra được Vexere: %s", e)
        if str(e).startswith("NEED_LOGIN"):
            _alert_login()
        return f"KB_ERROR: {e} (đã thử lại vẫn lỗi). Nếu chưa gọi lại lần nào thì gọi lại check_seats 1 lần nữa; vẫn lỗi thì báo khách em đang kiểm tra chỗ và hỏi khách muốn giường tầng trên hay dưới, đầu hay cuối xe để giữ giúp.", []


_trip_cache: dict[str, tuple[float, list]] = {}
DEFAULT_HOUR = {"Sài Gòn - Nha Trang": "20:00", "Sài Gòn - Nha Trang (VIP)": "22:15", "Nha Trang - Sài Gòn": "20:30",
                "Nha Trang - Sài Gòn (VIP)": "21:30", "Vũng Tàu - Nha Trang (VIP)": "20:30",
                "Nha Trang - Vũng Tàu (VIP)": "21:00"}


def day_trips(route: str, date: str, hour: str = "") -> list[str] | None:
    """Giờ các chuyến của 1 tuyến (thường hoặc VIP) trong ngày theo Vexere – để thấy cả chuyến sáng/trưa tăng cường.
    None nếu chưa bật Vexere hoặc KHÔNG đọc được (không biết ngày đó có chuyến sáng/trưa hay không)."""
    if not enabled() or route not in ROUTES:
        return None
    try:
        d = normalize_date(date)
        h = normalize_hour(hour or DEFAULT_HOUR.get(route, "20:00"))
    except VexereError:
        return None
    key = f"{route}|{d}"
    hit = _trip_cache.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        out = _worker._call("trips", (route, d, h), 600)
    except VexereError as e:
        log.warning("Không đọc được lịch chuyến Vexere: %s", e)
        return None
    if not out:
        return None  # trang không hiện danh sách giờ rõ ràng => không chắc
    _trip_cache[key] = (time.time(), out)
    return out


_last_alert = 0.0
_last_diag: dict[str, float] = {}


def _auto_diag(route: str, date: str, hour: str, text: str) -> None:
    """Không lấy được sơ đồ => tự chẩn đoán, ghi data/vexere_chan_doan.txt và báo lên trang điều hành
    (mỗi tuyến tối đa 1 lần/30 phút) để người cài bot biết trang khác ở đâu mà sửa."""
    if time.time() - _last_diag.get(route, 0) < 1800:
        return
    _last_diag[route] = time.time()
    try:
        d = diagnose(route, date, hour)
    except Exception as e:
        d = {"lỗi chẩn đoán": str(e)[:200]}
    lines = [f"{k}: {v}" for k, v in d.items()]
    body = f"Tra {route} {hour} {date}: {text.splitlines()[0][:200]}\n" + "\n".join(lines)
    try:
        (config.ROOT / "data" / "vexere_chan_doan.txt").write_text(body, encoding="utf-8")
    except Exception:
        pass
    log.warning("CHẨN ĐOÁN VEXERE\n%s", body)
    try:
        from .store import Store
        Store().add_handoff("he-thong:vexere", "SYSTEM", {
            "reason_code": "SYSTEM_ALERT", "priority": "NORMAL",
            "summary": ("🔧 Bot KHÔNG lấy được sơ đồ giường – chụp thẻ này gửi người cài bot để sửa. " + body)[:1500]})
    except Exception:
        log.exception("Không ghi được thẻ chẩn đoán")


def _alert_login() -> None:
    """Báo nhân viên đăng nhập lại Vexere (tối đa 1 lần/giờ)."""
    global _last_alert
    if time.time() - _last_alert < 3600:
        return
    _last_alert = time.time()
    from .notify import notify_staff
    from .store import Store
    msg = ("⚠️ Bot không tra/giữ được giường vì phiên đăng nhập Vexere đã hết. "
           "Trên máy chạy bot: tắt bot, chạy xem_vexere.bat, đăng nhập lại, gõ q, rồi bật lại bot.")
    try:  # hiện trên trang điều hành
        Store().add_handoff("he-thong:vexere", "SYSTEM", {"reason_code": "SYSTEM_ALERT", "priority": "URGENT", "summary": msg})
    except Exception:
        log.exception("Không ghi được cảnh báo lên trang điều hành")
    notify_staff(msg)
