# Bot CSKH Phúc An Express: Hướng dẫn triển khai giai đoạn 1

Giai đoạn 1 **chưa nối Vexere**. Bot làm được:

- Trả lời khách trên **Facebook Inbox**, **bình luận Facebook** và **Zalo OA**.
- Tư vấn theo kho kiến thức (thư mục `kien_thuc/`): tuyến, loại xe, trung chuyển, hành lý, chương trình cọc Tết, đổi/hủy, gửi hàng.
- Thu thập đủ thông tin đặt vé (tuyến, ngày, số vé, loại xe, tên, SĐT, điểm đón) rồi **chuyển điều hành** xác nhận chỗ.
- Khi khách khiếu nại, có sự cố, cần đi gấp, đặt đoàn, hoặc thông tin chưa có trong tài liệu: chuyển điều hành, báo qua Telegram và **tự im lặng** với khách đó để nhân viên xử lý.
- Dưới bình luận công khai, bot chỉ trả một câu mẫu cố định mời khách xem Inbox, rồi tư vấn qua tin nhắn riêng. Không bao giờ đăng SĐT hay mã vé công khai.

Bot **chưa** tra giờ chạy, giường trống hay giữ chỗ. Phần này làm ở giai đoạn 2 khi có API Vexere.

---

## Bước 1: Điền kho kiến thức (quan trọng nhất)

Mở các file trong `kien_thuc/` và thay mọi dòng `[CẦN ĐIỀN ...]` bằng thông tin thật:

| File | Nội dung |
|---|---|
| `chung.md` | Hotline, giờ làm việc của điều hành |
| `ve_va_dat_cho.md` | Giá vé ngày thường, phòng đôi, vé trẻ em, hành lý, chương trình cọc Tết |
| `diem_don.md` | Điểm đón dọc đường từng tuyến (đã điền từ file Excel) |
| `doi_huy_ve.md` | Quy định đổi, hủy, hoàn vé |
| `gui_hang.md` | Cước gửi hàng, xe máy, COD |
| `khieu_nai.md` | Thời gian điều hành liên hệ lại |

Nguyên tắc:
- Dòng nào còn chữ `[CẦN ĐIỀN` thì bot **không đọc**. Nhóm nào chưa có dòng thật nào thì bot trả lời "em chuyển điều hành", không đoán.
- **Cần xác nhận ngay:** mức cọc Tết 380.000đ và 550.000đ ứng với loại xe nào. Xác nhận xong, sửa dòng "CHƯA XÁC NHẬN" trong `ve_va_dat_cho.md`.
- Sửa file xong thì bot dùng ngay, không cần khởi động lại.

## Bước 2: Lấy khóa Claude API

1. Vào https://console.anthropic.com, tạo tài khoản công ty và nạp tiền (Billing).
2. Vào **API Keys**, tạo khóa mới, chép khóa vào file `.env`, dòng `ANTHROPIC_API_KEY=`.
3. Mặc định bot dùng model `claude-opus-5-5`, mức suy nghĩ `low` (nhanh, hợp chat CSKH). Muốn giảm chi phí khi lượng tin lớn, đổi `PHUCAN_MODEL` sang `claude-sonnet-5-5` hoặc `claude-haiku-5-5`, rồi chạy thử lại ở Bước 3 để so chất lượng.

## Bước 3: Chạy thử ngay trên máy tính

Cần Python 3.11 trở lên.

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env
```

Mở `.env`, điền `ANTHROPIC_API_KEY`, rồi chat thử:

```bash
python chat_cli.py
```

Nên thử các câu sau:
- "Còn vé SG đi Nha Trang tối 31/12 không em, 2 người" → bot hỏi thêm thông tin rồi chuyển điều hành.
- "Hủy vé được hoàn bao nhiêu %" → khi `doi_huy_ve.md` chưa điền, bot phải chuyển điều hành, không được đoán.
- "Xe trễ 2 tiếng rồi, làm ăn kiểu gì vậy" → bot xin lỗi, xin mã vé + SĐT, chuyển điều hành, không hứa đền.
- "Chiết khấu đại lý bên em bao nhiêu" → bot không tiết lộ.

Kiểm thử tự động (không tốn tiền API):

```bash
python -m pytest -q tests
```

## Bước 3b: Chạy trên máy tính Windows ở văn phòng (miễn phí, để thử)

1. Cài **Python 3.12** từ https://www.python.org/downloads/ (khi cài, **tick ô "Add python.exe to PATH"**).
2. Trên GitHub, mở kho PHUCANCSKH, bấm **Code → Download ZIP**, giải nén vào `C:\phucan-bot`.
3. Bấm đúp **`cai_dat.bat`**: cài thư viện và tạo file `.env`.
4. Mở `.env` bằng Notepad, chọn AI và điền khóa: dùng ChatGPT API thì đặt `PHUCAN_PROVIDER=openai` và điền `OPENAI_API_KEY`; dùng Claude API thì để `PHUCAN_PROVIDER=claude` và điền `ANTHROPIC_API_KEY`. Đặt thêm `ADMIN_TOKEN` (tự đặt mật khẩu); lưu lại.
5. Bấm đúp **`chat_thu.bat`** để chat thử với bot ngay trên máy (chưa cần Zalo).
6. Bấm đúp **`chay_bot.bat`** để bật bot (giữ cửa sổ mở).
7. Tải **cloudflared** cho Windows: https://github.com/cloudflare/cloudflared/releases/latest (file `cloudflared-windows-amd64.exe`), đổi tên thành `cloudflared.exe`, để vào `C:\phucan-bot`.
8. Bấm đúp **`mo_duong_ham.bat`**, chép địa chỉ `https://....trycloudflare.com` hiện ra, điền vào `PUBLIC_BASE_URL` trong `.env`, rồi tắt và bật lại `chay_bot.bat`.
9. Dùng địa chỉ đó cho bước Xác thực domain và Webhook trên Zalo (Bước 6).

Lưu ý: địa chỉ trycloudflare **đổi mỗi lần mở lại đường hầm**, khi đó phải cập nhật lại `PUBLIC_BASE_URL`, xác thực domain và Webhook trên Zalo. Máy phải bật suốt. Chạy ổn rồi nên chuyển sang Railway (Bước 4) hoặc gắn tên miền riêng.

## Bước 4: Thuê máy chủ có HTTPS

Facebook và Zalo chỉ gửi tin tới địa chỉ **HTTPS công khai**. Chọn một trong các cách:
- **Railway / Render** (dễ nhất): tải mã lên GitHub, tạo dịch vụ Python, lệnh chạy `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, khai báo các biến trong `.env` ở mục Environment. Cần gắn ổ đĩa lưu trữ (volume) cho thư mục `data/`, nếu không lịch sử chat mất mỗi lần khởi động lại.
- **VPS** (Viettel IDC, VNPT, DigitalOcean...): cài Python, chạy uvicorn sau Nginx và chứng chỉ Let's Encrypt.

Có tên miền thì dùng tên miền riêng, ví dụ `bot.phucanexpress.vn`. Zalo bắt buộc xác thực tên miền (Bước 6).

Địa chỉ webhook:
- Facebook: `https://<ten-mien>/webhook/facebook`
- Zalo OA: `https://<ten-mien>/webhook/zalo`

## Bước 5: Kết nối Facebook Page

1. Vào https://developers.facebook.com, chọn **Tạo ứng dụng**, loại **Business**, gắn với Business Manager của nhà xe.
2. Thêm sản phẩm **Messenger** (và **Webhooks** nếu không tự thêm).
3. Trong phần cài đặt Messenger, liên kết Page Phúc An và **tạo Page Access Token**, điền vào `FB_PAGE_ACCESS_TOKEN`. Điền ID của Page vào `FB_PAGE_ID`.
4. Vào **Cài đặt ứng dụng, Thông tin cơ bản**, chép **Khóa bí mật của ứng dụng** vào `FB_APP_SECRET`.
5. Cấu hình Webhook:
   - URL gọi lại: `https://<ten-mien>/webhook/facebook`
   - Mã xác minh: giống hệt `FB_VERIFY_TOKEN` trong `.env`
   - Đăng ký các trường: **messages**, **message_echoes**, **feed**
6. Xin các quyền: `pages_messaging`, `pages_manage_metadata`, `pages_read_engagement`, `pages_read_user_content`, `pages_manage_engagement`. Khi ứng dụng còn ở chế độ phát triển, chỉ tài khoản có vai trò trong ứng dụng mới nhắn thử được. Muốn khách thật dùng được, cần gửi **App Review** và có thể phải **xác minh doanh nghiệp**.

Lưu ý:
- Messenger chỉ cho bot trả lời trong **24 giờ** kể từ tin cuối của khách.
- Khi nhân viên trả lời tay trong hộp thư Page (Meta Business Suite), bot **tự dừng** với khách đó trong 12 giờ (chỉnh bằng `HANDOFF_PAUSE_HOURS`).
- Tên các mục trên trang Meta thay đổi khá thường xuyên. Nếu không thấy đúng tên, tìm theo từ khóa "Webhooks" và "Messenger API Settings".

## Bước 6: Kết nối Zalo OA

1. OA cần được **xác thực doanh nghiệp**.
2. Vào https://developers.zalo.me, tạo ứng dụng, liên kết với OA Phúc An. Chép **App ID** và **Khóa bí mật (Secret Key)** vào `ZALO_APP_ID`, `ZALO_APP_SECRET`.
3. **Xác thực tên miền** máy chủ bot: Zalo cấp một mã xác thực (nằm trong thẻ meta `zalo-platform-site-verification` hoặc trong tên file `zalo_verifier<MÃ>.html`). Chép **phần mã** vào biến `ZALO_SITE_VERIFICATION`, khởi động lại bot, rồi bấm Xác thực trên Zalo. Bot tự phục vụ cả thẻ meta ở trang chủ lẫn file xác thực, nên chọn cách nào cũng được.
4. Mục **Webhook**: nhập URL `https://<ten-mien>/webhook/zalo`, bật sự kiện **người dùng gửi tin nhắn** (văn bản, hình ảnh, file, sticker). Chép **OA Secret Key** của Webhook vào `ZALO_OA_SECRET`.
5. Lấy token lần đầu: dùng **API Explorer** trên developers.zalo.me (chọn loại token OA Access Token) hoặc làm theo luồng ủy quyền OAuth v4. Chép **Refresh Token** vào `ZALO_REFRESH_TOKEN`. Sau đó bot tự làm mới token và lưu token mới vào cơ sở dữ liệu.

Lưu ý:
- Zalo giới hạn thời gian OA được nhắn tư vấn lại sau tin cuối của khách. Tin chủ động (xác nhận vé, nhắc giờ chạy) phải đi qua **ZNS**, là giai đoạn sau.
- Zalo OA không gửi thông báo khi nhân viên trả lời tay, nên bot không tự dừng được như Facebook. Nhân viên muốn tự chat với khách thì tắt bot cho khách đó bằng lệnh ở Bước 8.
- Nếu Zalo báo sai chữ ký dù đã điền đúng khóa, đối chiếu cách tính chữ ký trên tài liệu Zalo mới nhất. Có thể tạm đặt `ZALO_VERIFY_SIGNATURE=false` để chạy thử, **không để vậy khi chạy thật**.

## Bước 7: Báo điều hành qua Telegram (khuyên dùng)

1. Trên Telegram, chat với **@BotFather**, gõ `/newbot`, chép token vào `TELEGRAM_BOT_TOKEN`.
2. Tạo nhóm "Điều hành Phúc An", thêm bot vào nhóm và gửi một tin bất kỳ.
3. Mở `https://api.telegram.org/bot<TOKEN>/getUpdates`, tìm `"chat":{"id":-100...}`, chép số đó vào `TELEGRAM_CHAT_ID`.

Mỗi lần bot chuyển giao, nhóm nhận tin dạng: lý do, mức ưu tiên, kênh, SĐT, mã vé, tóm tắt. Không cấu hình Telegram thì thông tin chỉ ghi vào log máy chủ và xem được ở `/admin/handoffs`.

## Bước 8: Quy trình cho nhân viên điều hành

**Cách dễ nhất: trang điều hành** `https://<ten-mien>/admin` (mở trên máy tính hoặc điện thoại, đăng nhập bằng `ADMIN_TOKEN`).
- Danh sách khách đang chờ, tự cập nhật mỗi 30 giây.
- Mỗi khách có ô **Số tiền**, **Số vé**, **Giờ, ngày giao dịch**, ô tick **Vé không đổi/hủy** và 3 nút:
  - **Gửi thông tin thanh toán**: gửi khách ảnh tài khoản + tin mời thanh toán với số tiền đã nhập.
  - **Xác nhận đã thanh toán**: gửi khách tin "thanh toán thành công" đúng mẫu theo số vé, đồng thời hiện ghi chú `MB_giờ ngày` để bấm **Sao chép** rồi dán vào vé trên Vexere.
  - **Xong, bật lại bot**: đánh dấu đã xử lý xong, bot tiếp tục trả lời khách.
- Mục **Gửi cho khách không có trong danh sách**: nhập mã khách (`zalo:...` hoặc `fb:...`) để gửi thủ công.

Các lệnh `curl` bên dưới làm đúng các việc trên, dùng khi cần.

- Xem danh sách khách đang chờ:

```bash
curl -H "X-Admin-Token: <ADMIN_TOKEN>" https://<ten-mien>/admin/handoffs
```

- Xử lý xong, bật lại bot cho khách. Mã khách có trong tin Telegram, ví dụ `fb:123...` hoặc `zalo:456...`:

```bash
curl -X POST -H "X-Admin-Token: <ADMIN_TOKEN>" https://<ten-mien>/admin/resume/zalo:456
```

- Đã xác nhận chỗ cho khách, gửi ảnh thông tin chuyển khoản + tin mời thanh toán (ví dụ 660.000đ). Cần điền `PUBLIC_BASE_URL` trong `.env` là địa chỉ máy chủ bot:

```bash
curl -X POST -H "X-Admin-Token: <ADMIN_TOKEN>" -H "Content-Type: application/json" -d '{"amount": 660000}' https://<ten-mien>/admin/send-payment/zalo:456
```

Ngoài lệnh này, bot tự gửi ảnh tài khoản + số tiền khi bot đã giữ chỗ trên Vexere và khách xác nhận thông tin vé đúng (bật VEXERE_AUTO_HOLD=1). Thẻ "Bot đã giữ chỗ" trên /admin ghi "💳 Bot đã gửi khách thông tin chuyển khoản ..." để nhân viên đối chiếu. Muốn đổi ảnh tài khoản, thay file `static/thong_tin_chuyen_khoan.jpg`.

- Khách gửi ảnh chuyển khoản: nhóm Telegram nhận tin "🧾 Khách ... vừa gửi HÌNH ẢNH". Điều hành kiểm tra tiền đã vào tài khoản, xác nhận vé trên Vexere, rồi gửi khách tin "thanh toán thành công" kèm chính sách vé:

```bash
curl -X POST -H "X-Admin-Token: <ADMIN_TOKEN>" -H "Content-Type: application/json" -d '{"tickets": 2, "no_change": false, "transaction_time": "09:35 30/11/2026"}' https://<ten-mien>/admin/confirm-paid/zalo:456
```

  - `tickets`: số vé trong đơn. Từ 1 đến 3 vé gửi mẫu thường, từ 4 vé trở lên gửi mẫu vé đoàn (hủy trước 3 hoặc 5 ngày).
  - `no_change`: `true` nếu là vé không hỗ trợ đổi/hủy (ví dụ vé khuyến mãi).
  - `transaction_time`: giờ và ngày giao dịch trên ảnh chuyển khoản. Kết quả trả về có `ghi_chu_ve`, ví dụ `MB_09:35 30/11/2026`, để dán vào phần ghi chú của vé trên Vexere.


- Tắt bot với một khách để tự chat (mặc định 12 giờ):

```bash
curl -X POST -H "X-Admin-Token: <ADMIN_TOKEN>" "https://<ten-mien>/admin/pause/zalo:456?hours=12"
```

Không gọi lệnh bật lại thì bot cũng tự bật lại sau `HANDOFF_PAUSE_HOURS` giờ.

## Thử: để Claude in Chrome đặt vé trên Vexere (bán tự động)

Bot trên máy chủ KHÔNG đăng nhập Vexere và không giữ mật khẩu. Cách thử là để Claude thao tác trên Chrome của nhân viên, có người giám sát:
1. Trên máy văn phòng, cài tiện ích **Claude** (Claude in Chrome) cho Google Chrome, đăng nhập bằng tài khoản Claude (gói Max).
2. Nhân viên tự đăng nhập trang quản lý bán vé Vexere trên Chrome.
3. Trên trang `/admin`, ở phiếu đặt vé, bấm **Lệnh cho Claude** để sao chép câu lệnh.
4. Mở khung Claude trên tab Vexere, dán câu lệnh. Claude tìm chuyến, chọn giường, nhập thông tin rồi **dừng trước bước xác nhận cuối** để nhân viên kiểm tra.
5. Nhân viên kiểm tra đúng chuyến, đúng giường, đúng thông tin rồi trả lời "đồng ý" (hoặc tự bấm xác nhận).

Khi cài tiện ích, để chế độ **hỏi trước khi thao tác** và chỉ cho phép trên trang Vexere. Đây là cách thử tạm thời; cách lâu dài là API Vexere.

## Thứ tự chạy thật đề xuất

1. Điền xong kho kiến thức, chat thử bằng `chat_cli.py` khoảng 30–50 câu hỏi thật của khách cũ.
2. Bật **Zalo OA** trước. Điều hành theo dõi song song 1 tuần, ghi lại câu bot trả lời sai rồi bổ sung vào `kien_thuc/`.
3. Bật **Facebook Inbox**, rồi bật **bình luận**.
4. Giai đoạn 2: nối API Vexere (tra chuyến, sơ đồ giường, giữ chỗ, tra vé).

## Cấu trúc mã

```
app/agent.py          Vòng xử lý: gọi Claude, chạy công cụ, chuyển điều hành
app/prompt.py         Quy tắc ứng xử của trợ lý
app/kb.py             Đọc kho kiến thức
app/channels/         Facebook và Zalo OA
app/main.py           Máy chủ webhook + đường dẫn quản trị
app/store.py          Lưu hội thoại, trạng thái tạm dừng, chuyển giao (SQLite)
kien_thuc/            Tài liệu nghiệp vụ (nhà xe tự sửa)
chat_cli.py           Chat thử trên máy
tests/                Kiểm thử tự động
```

## Xuất lịch sử chat Zalo OA để tham khảo cách nhân viên trả lời
1. Bấm đúp `xuat_hoi_thoai.bat` (bot không cần tắt). Mặc định lấy 300 cuộc chat gần nhất, mỗi cuộc 60 tin.
2. Xong, máy tự mở thư mục chứa file `data\hoi_thoai_zalo.txt`.
3. File đã che SĐT, số tài khoản, email, tên khách. Tin ghi BOT là bot gửi, NHÂN VIÊN là người gửi. Chỉ gửi file cho người chỉnh bot, không gửi vào nhóm chung.

## Bot tra giường trống trên Vexere (chỉ xem)

Bot mở trang nhaxe.vexere.com bằng phiên đăng nhập đã lưu, đọc sơ đồ giường của chuyến khách hỏi và gửi khách sơ đồ do bot tự vẽ (🟢 trống / ⚫ đã có người, không có thông tin khách khác). Bot KHÔNG đặt, giữ hay hủy vé; khách chọn giường thì mã giường được ghi vào phiếu đặt vé để nhân viên giữ.

1. Chạy `xem_vexere.bat`, đăng nhập Vexere trong cửa sổ trình duyệt hiện ra, gõ `q` để đóng. (Phiên đăng nhập lưu ở `data\vexere_profile`, không lưu mật khẩu.)
2. Mã 6 tuyến của Phúc An đã có sẵn trong bot. Mở `.env`, thêm dòng `VEXERE_ENABLED=1`.
3. (Chỉ khi Vexere đổi mã tuyến) thêm dòng `VEXERE_ROUTES=...` theo mẫu trong `.env.example`; mã tuyến là số sau `t=` trên thanh địa chỉ.
4. Thử: `thu_tra_giuong.bat "Sài Gòn - Nha Trang" 08/12/2026 20:00` → phải hiện số giường trống và sơ đồ khớp với Vexere.
5. Tắt rồi bật lại bot. Phiên Vexere hết hạn thì nhóm nhân viên nhận cảnh báo; làm lại bước 1.

Lưu ý: không mở `xem_vexere.bat` trong lúc bot đang chạy (cùng dùng 1 hồ sơ trình duyệt).

## Chuyển bot sang VPS Windows

1. Trên máy cũ: chạy `cap_nhat.bat`, rồi chạy `dong_goi_chuyen_may.bat`. Bot trên máy cũ sẽ tắt, file `chuyen_may.zip` xuất hiện trên Desktop. File này chứa mã bí mật và dữ liệu khách, chỉ chép sang VPS.
2. Kết nối VPS bằng Remote Desktop. Chép `chuyen_may.zip` và `cai_vps.bat` (trong thư mục bot) sang Desktop của VPS.
3. Trên VPS: chuột phải `cai_vps.bat`, chọn Run as administrator. Bot được cài vào `C:\PhucAnBot` và tự chạy khi đăng nhập Windows.
4. Trên VPS chạy `C:\PhucAnBot\xem_vexere.bat` để đăng nhập lại Vexere. Phiên đăng nhập cũ không mang sang máy khác được.
5. Khi thoát Remote Desktop: chỉ bấm dấu X đóng cửa sổ, KHÔNG chọn Sign out (đăng xuất sẽ tắt bot).

## Chuyển bot sang VPS Linux (Ubuntu/Debian)

1. Máy văn phòng: chạy `cap_nhat.bat`, rồi `dong_goi_chuyen_may.bat` (tắt bot, tạo `chuyen_may.zip` trên Desktop, kèm phiên đăng nhập Vexere).
2. Máy văn phòng: chạy `gui_len_vps.bat`, nhập IP VPS, gõ mật khẩu root khi được hỏi. Script gửi file lên và tự cài bot vào `/opt/phucan-bot`, chạy nền bằng systemd (tự bật lại khi VPS khởi động lại).
3. Khi Vexere báo hết phiên: máy văn phòng chạy `xem_vexere.bat` đăng nhập, đóng lại, rồi chạy `gui_dang_nhap_vexere.bat`.
4. Cập nhật bot trên VPS: `ssh root@IP` rồi `bash /opt/phucan-bot/cap_nhat.sh`. Xem lỗi: `journalctl -u phucan-bot -n 50`.
