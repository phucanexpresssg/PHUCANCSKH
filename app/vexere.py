"""Tra sơ đồ giường trên trang quản lý nhà xe Vexere (nhaxe.vexere.com) – CHỈ XEM, không đặt/giữ/hủy.

Dùng lại phiên đăng nhập đã lưu bằng xem_vexere.bat (data/vexere_profile), không lưu mật khẩu.
Mỗi tuyến trên Vexere có 1 mã (số t=... trên thanh địa chỉ), khai trong .env:
  VEXERE_ROUTES=Sài Gòn - Nha Trang=2039098;Sài Gòn - Nha Trang (VIP)=...;Nha Trang - Sài Gòn=...
"""

import logging
import queue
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
_READ_JS = """() => {
  const sheet = document.querySelector('.vbooking-sheet');
  if (!sheet) return null;
  const seats = [];
  for (const li of sheet.querySelectorAll('ul.vbooking-coach li.seat')) {
    const code = (li.querySelector('.seat-code')?.textContent || '').trim();
    const pos = li.getAttribute('data-position') || '';
    if (!code || !pos) continue;
    const free = li.classList.contains('empty-ticket') && !li.querySelector('.booking, .paid, .lock-seat');
    seats.push({code, pos, free});
  }
  const head = [...document.querySelectorAll('.text-bold')].map(e => e.textContent.trim());
  const prices = [...document.querySelectorAll('.guide-seat-group-bks span')].map(e => e.textContent.trim());
  return {seats, head, prices, loggedIn: !!document.querySelector('#bms-header')};
}"""


class VexereError(Exception):
    pass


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


def summarize(route: str, date: str, hour: str, data: dict) -> str:
    seats = data.get("seats") or []
    free = [s["code"] for s in seats if s["free"]]
    if not seats:
        return f"NOT_FOUND: không thấy sơ đồ ghế chuyến {hour} ngày {date} tuyến {route} (có thể chưa mở bán hoặc không có chuyến)."
    head = [h for h in data.get("head") or [] if h]
    if head and hour not in head:
        return f"NOT_FOUND: Vexere không có chuyến {hour} ngày {date} tuyến {route}."
    return (f"OK: chuyến {hour} ngày {date}, tuyến {route}: còn {len(free)}/{len(seats)} giường trống"
            f" ({', '.join(free) if free else 'hết chỗ'}).\n"
            "SƠ ĐỒ CHỮ (chỉ dùng khi không gửi được ảnh):\n" + render_map(seats))


class _Worker:
    """1 luồng riêng giữ trình duyệt (Playwright không chạy chung nhiều luồng)."""

    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self.cache: dict[str, tuple[float, str]] = {}

    def ask(self, route: str, date: str, hour: str, timeout: float = 60) -> tuple[str, list]:
        key = f"{route}|{date}|{hour}"
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._loop, daemon=True, name="vexere")
            self.thread.start()
        box: queue.Queue = queue.Queue()
        self.q.put((route, date, hour, box))
        try:
            ok, out = box.get(timeout=timeout)
        except queue.Empty:
            raise VexereError("Vexere phản hồi quá lâu.")
        if not ok:
            raise VexereError(out)
        self.cache[key] = (time.time(), out)
        return out

    def _loop(self):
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
                route, date, hour, box = item
                try:
                    if ctx is None:
                        ctx = p.chromium.launch_persistent_context(
                            str(PROFILE), headless=config._get("VEXERE_HEADLESS", "1") != "0")
                    box.put((True, self._read(ctx, route, date, hour)))
                except VexereError as e:
                    box.put((False, str(e)))
                except Exception as e:  # trình duyệt chết => mở lại ở lần sau
                    log.exception("Lỗi đọc Vexere")
                    box.put((False, f"Lỗi đọc Vexere: {str(e).splitlines()[0][:150]}"))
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
    def _read(ctx, route: str, date: str, hour: str) -> str:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("about:blank")
        page.goto(trip_url(ROUTES[route], date, hour), wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector(".vbooking-sheet ul.vbooking-coach li.seat", timeout=20000)
            page.wait_for_timeout(1500)  # chờ sơ đồ vẽ xong
        except Exception:
            data = page.evaluate(_READ_JS) or {}
            if not data.get("loggedIn"):
                raise VexereError("NEED_LOGIN: phiên đăng nhập Vexere đã hết, nhân viên chạy xem_vexere.bat để đăng nhập lại.")
            return summarize(route, date, hour, data), []
        data = page.evaluate(_READ_JS) or {}
        text = summarize(route, date, hour, data)
        return text, (data.get("seats") or []) if text.startswith("OK") else []


_worker = _Worker()


def shutdown() -> None:
    """Đóng trình duyệt (dùng cho công cụ chạy thử)."""
    if _worker.thread and _worker.thread.is_alive():
        _worker.q.put(None)
        _worker.thread.join(timeout=10)


def check_seats(route: str, date: str, hour: str) -> tuple[str, list]:
    """(kết quả dạng chữ cho bot, danh sách ghế để vẽ ảnh – rỗng nếu không tra được)."""
    if not enabled():
        return "NOT_FOUND: chưa bật tra giường Vexere, nói khách điều hành sẽ kiểm tra chỗ.", []
    if route not in ROUTES:
        return f"NOT_FOUND: chưa khai mã tuyến '{route}' trên Vexere. Các tuyến tra được: {', '.join(ROUTES)}.", []
    try:
        return _worker.ask(route, normalize_date(date), normalize_hour(hour))
    except VexereError as e:
        log.warning("Không tra được Vexere: %s", e)
        if str(e).startswith("NEED_LOGIN"):
            _alert_login()
        return f"KB_ERROR: {e} Nói khách điều hành sẽ kiểm tra chỗ.", []


_last_alert = 0.0


def _alert_login() -> None:
    """Báo nhân viên đăng nhập lại Vexere (tối đa 1 lần/giờ)."""
    global _last_alert
    if time.time() - _last_alert < 3600:
        return
    _last_alert = time.time()
    from .notify import notify_staff
    notify_staff("⚠️ Bot không tra được giường vì phiên đăng nhập Vexere đã hết. "
                 "Trên máy chạy bot: tắt bot, chạy xem_vexere.bat, đăng nhập lại, gõ q, rồi bật lại bot.")
