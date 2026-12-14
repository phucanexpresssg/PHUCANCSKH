"""Kiểm tra vì sao bot Facebook không tự trả lời. Bấm đúp thu_facebook.bat.
Chỉ đọc cấu hình và hỏi Facebook (không in mã truy cập ra màn hình)."""

import httpx

from app import config

OK, BAD, WARN = "[OK]", "[LOI]", "[CHU Y]"  # cửa sổ cmd không hiện được biểu tượng ✅/❌
NEED_SCOPES = {"pages_messaging", "pages_manage_metadata", "pages_read_engagement", "pages_show_list"}
NEED_FIELDS = {"messages", "message_echoes"}


def graph(path: str, token: str, method: str = "GET", **params):
    url = f"https://graph.facebook.com/{config.FB_GRAPH_VERSION}/{path}"
    r = httpx.request(method, url, params={"access_token": token, **params}, timeout=20)
    try:
        return r.json()
    except ValueError:
        return {"error": {"message": f"HTTP {r.status_code}"}}


def main() -> None:
    print("=== KIỂM TRA FACEBOOK ===\n")
    problems = 0
    for name, val in (("FB_APP_SECRET", config.FB_APP_SECRET), ("FB_VERIFY_TOKEN", config.FB_VERIFY_TOKEN)):
        print(f"{OK if val else BAD} {name} trong .env: {'có' if val else 'CHƯA CÓ'}")
        problems += not val
    if not config.FB_PAGES:
        print(f"{BAD} Chưa có mã truy cập Page (FB_PAGE_ID + FB_PAGE_ACCESS_TOKEN, hoặc FB_PAGE_TOKENS) trong .env.")
        print("   => Bot chưa nối với Facebook. Làm theo HUONG_DAN.md mục Facebook.")
        return
    env = config.ROOT / ".env"
    lines = [l.split("=", 1)[0] for l in env.read_text(encoding="utf-8", errors="ignore").splitlines()
             if l.strip().startswith(("FB_PAGE_TOKENS", "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN"))] if env.exists() else []
    print(f"File .env đang đọc: {env}")
    print(f"Các dòng mã Page trong .env: {', '.join(lines) or 'không có'}")
    if len(lines) != len(set(lines)):
        problems += 1
        print(f"{BAD} Có dòng bị LẶP (2 dòng cùng tên) - bot chỉ dùng 1 dòng, có thể là dòng cũ. Xóa dòng cũ đi.")
    for page_id, token in config.FB_PAGES.items():
        print(f"\n--- Page {page_id} ---")
        dbg = graph("debug_token", token, input_token=token).get("data") or {}
        if dbg:
            scopes = set(dbg.get("scopes") or [])
            print(f"   Mã này thuộc ỨNG DỤNG ID {dbg.get('app_id')} ({dbg.get('application', '')}), "
                  f"loại {dbg.get('type')}, Page {dbg.get('profile_id', '?')}")
            print(f"   Quyền đang có: {', '.join(sorted(scopes)) or 'không có'}")
            miss = NEED_SCOPES - scopes
            if miss:
                problems += 1
                print(f"{BAD} Mã THIẾU quyền: {', '.join(sorted(miss))}")
                print("   => Nếu ID ứng dụng ở trên KHÁC ID ứng dụng mới (xem trên developers.facebook.com) thì .env vẫn "
                      "là MÃ CŨ: bấm Tạo mã mới và thay vào .env.")
                print("   => Nếu đúng ứng dụng mới: Cài đặt API Messenger > Thêm trang > Chỉnh sửa quyền trước đó > BẬT HẾT "
                      "công tắc, rồi bấm Tạo mã MỚI và thay vào .env. Tài khoản tạo mã phải có TOÀN QUYỀN trên Page.")
        me = graph("me", token, fields="id")
        err = me.get("error") or {}
        if err.get("code") == 190 or err.get("type") == "OAuthException" and "expired" in err.get("message", "").lower():
            problems += 1
            print(f"{BAD} Mã truy cập Page HẾT HẠN / bị thu hồi (mã lỗi {err.get('code')}): {err.get('message', '')[:160]}")
            print("   => Lấy lại mã truy cập Page, sửa .env rồi bật lại bot.")
            continue
        if err:
            # mã vẫn hợp lệ nhưng thiếu quyền đọc Page (pages_read_engagement) - bot nhắn tin KHÔNG cần quyền này
            print(f"{WARN} Mã truy cập còn hiệu lực nhưng thiếu quyền đọc Page (mã lỗi {err.get('code')}). Bot nhắn tin "
                  "không cần quyền này, kiểm tra tiếp...")
        else:
            print(f"{OK} Mã truy cập dùng được.")
        if me.get("id") and str(me.get("id")) != str(page_id):
            problems += 1
            print(f"{WARN} Mã này là của {me.get('id')}, không phải Page {page_id} (cần mã truy cập PAGE, không phải mã cá nhân).")
        subs = graph(f"{page_id}/subscribed_apps", token)
        if "error" in subs:
            problems += 1
            e = subs["error"]
            print(f"{BAD} Không xem được app đã nối Page (mã lỗi {e.get('code')}): {e.get('message', '')[:200]}")
            print("   => Mã truy cập Page thiếu quyền pages_manage_metadata / pages_messaging. Tạo lại mã truy cập Page "
                  "(Graph API Explorer hoặc Messenger > Cài đặt > Tạo mã) và tick đủ: pages_messaging, "
                  "pages_manage_metadata, pages_read_engagement, pages_show_list. Sửa .env rồi bật lại bot.")
            continue
        apps = subs.get("data") or []
        if not apps:
            problems += 1
            print(f"{BAD} Page CHƯA nối với app (Facebook không gửi tin nhắn tới bot).")
            if input("   Nối Page với app ngay bây giờ? (c/k): ").strip().lower() == "c":
                r = graph(f"{page_id}/subscribed_apps", token, "POST",
                          subscribed_fields="messages,message_echoes,message_reactions,feed")
                print(f"   {OK + ' Đã nối.' if r.get('success') else BAD + ' Không nối được: ' + str(r)[:200]}")
            continue
        for a in apps:
            fields = set(a.get("subscribed_fields") or [])
            miss = NEED_FIELDS - fields
            print(f"{OK if not miss else BAD} App {a.get('name')}: nhận {', '.join(sorted(fields)) or 'không có gì'}")
            if miss:
                problems += 1
                print(f"   => Thiếu {', '.join(sorted(miss))}. Trong trang Meta for Developers > Messenger > Webhooks, "
                      "bấm Add Subscriptions và tick messages, message_echoes.")
    print("\n=== Những chỗ công cụ này KHÔNG tự xem được (kiểm tra tay) ===")
    print("1. App ở chế độ Live/Published chưa? Nếu app còn ở chế độ phát triển (Development), bot CHỈ trả lời người có vai")
    print("   trò trong app (quản trị viên/người thử); khách thường nhắn sẽ KHÔNG tới bot. Cần quyền pages_messaging được")
    print("   duyệt (Advanced Access) và chuyển app sang Live.")
    print("2. Địa chỉ Webhook (Callback URL) trong app phải là: <địa chỉ đường hầm>/webhook/facebook, và đường hầm")
    print("   (mo_duong_ham.bat / mo_ngrok.bat) phải đang chạy. Mỗi lần ngrok đổi địa chỉ thì phải sửa lại Callback URL.")
    print("3. Khi khách nhắn, cửa sổ chay_bot.bat phải hiện dòng 'Facebook: khách fb:... nhắn'. Không thấy dòng này =>")
    print("   Facebook chưa gửi tin tới bot (xem mục 1, 2). Thấy mà không trả lời => chụp log gửi người cài bot.")
    print("4. Nhân viên vừa trả lời tay trong hộp thư Page thì bot nhường khách đó vài giờ (vào /admin bấm Tiếp tục).")
    print(f"\n{'Không thấy lỗi cấu hình.' if not problems else f'Có {problems} chỗ cần sửa ở trên.'}")


if __name__ == "__main__":
    main()
