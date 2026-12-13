"""Kiểm tra vì sao bot Facebook không tự trả lời. Bấm đúp thu_facebook.bat.
Chỉ đọc cấu hình và hỏi Facebook (không in mã truy cập ra màn hình)."""

import httpx

from app import config

OK, BAD, WARN = "✅", "❌", "⚠️"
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
    for page_id, token in config.FB_PAGES.items():
        print(f"\n--- Page {page_id} ---")
        me = graph("me", token, fields="id,name")
        if "error" in me:
            problems += 1
            print(f"{BAD} Mã truy cập Page KHÔNG dùng được: {me['error'].get('message', '')[:200]}")
            print("   => Lấy lại mã truy cập Page (mã hết hạn / đổi mật khẩu / gỡ quyền app), sửa .env rồi bật lại bot.")
            continue
        print(f"{OK} Mã truy cập dùng được, Page: {me.get('name')}")
        if str(me.get("id")) != str(page_id):
            problems += 1
            print(f"{WARN} Mã này là của {me.get('id')}, không phải Page {page_id} (cần mã truy cập PAGE, không phải mã cá nhân).")
        subs = graph(f"{page_id}/subscribed_apps", token)
        if "error" in subs:
            problems += 1
            print(f"{BAD} Không xem được app đã nối Page: {subs['error'].get('message', '')[:200]}")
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
