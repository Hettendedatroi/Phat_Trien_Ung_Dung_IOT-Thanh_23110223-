# Bài 6 — Xây giao diện giám sát, điều khiển
Họ tên: ... · MSSV: 23110223 · Nhóm: nhom01

## File trong repo này
- `dashboard/index.html` — giao diện: số đo + đơn vị + "cập nhật lúc", cảnh báo dữ liệu cũ, nút lệnh, bảng trạng thái lệnh
- `api/server.py` — API: đọc DB Bài 5, kiểm quyền token, gửi lệnh có `cmd_id`, nhận ack, xử lý quá hạn
- `firmware/firmware.ino` — firmware Bài 4 + nhận lệnh JSON có `cmd_id`/`exp`, gửi ack, chống trùng (tìm chữ `BAI6`)
- `cmd_ack_log.txt` — log đầy đủ của API (mọi lệnh, ack, quá hạn, từ chối)
- `node_log.txt` — log của node (topic `nhom01/node01/log`) do API ghi lại, dùng để truy vết
- `log_cmd_ack.txt` — trích cặp lệnh/ack thật (điều khiển bơm trên mô hình), ghép log API + log node theo cmd_id
- `log_timeout.txt` / `log_denied.txt` — log hai ca lỗi

## Cách chạy lại (PowerShell)
1. Broker: `cd bai4; docker compose up -d`
2. Bài 5 — service ghi DB (cửa sổ 1): `cd bai5; py ingest\ingest_service.py` (đặt `MQTT_*` trước)
3. Nạp `bai6/firmware/firmware.ino` vào ESP32 (cùng `secrets.h` như Bài 4)
4. API + dashboard (cửa sổ 2, trong thư mục `bai6`):
```powershell
$env:MQTT_HOST="localhost"; $env:MQTT_USER="nhom01"; $env:MQTT_PASS="<mật khẩu>"
$env:OPERATOR_TOKEN="<token vận hành>"; $env:VIEWER_TOKEN="<token chỉ xem>"; $env:PYTHONUTF8="1"
py api\server.py
```
5. Mở http://localhost:8090 và nhập token.

## Giao thức lệnh – ack
| | Topic | Nội dung |
|---|---|---|
| Lệnh (API → node) | `nhom01/node01/cmd`, QoS 1, **không retained** | `{"cmd_id":"335aa507e3b4","cmd":"ON","exp":1797528236}` |
| Ack (node → API) | `nhom01/node01/ack` | `{"cmd_id":"335aa507e3b4","device_id":"node01","cmd":"ON","result":"ok","reason":"da bat bom","duplicate":false,"state":"CHAY","ts":...}` |

- `cmd_id`: 12 ký tự hex ngẫu nhiên (từ UUID4), duy nhất cho mỗi lệnh.
- **Thời hạn hiệu lực** `exp` = giờ gửi + 10 s (epoch UTC), độc lập với **thời gian chờ ack** 5 s.
  Node đồng bộ giờ bằng NTP; lệnh quá `exp` hoặc node chưa có giờ → node từ chối, không thực thi lệnh cũ sau khi nối lại.
- **Trùng `cmd_id`** (16 lệnh gần nhất): node không thực thi lại, không đặt lại thời gian chạy an toàn, chỉ gửi lại ack cũ với `duplicate:true`.

## Luồng điều khiển (D0)
```
Trình duyệt ──POST /api/cmd + token──► API
                                        │ 1. Kiểm quyền: token sai → 401, vai viewer → 403
                                        │    → ghi DENIED, KHÔNG publish (dừng ở đây)
                                        │ 2. Tạo cmd_id, lưu "Đang chờ", publish (QoS1, không retained)
                                        ▼
                                   Mosquitto ──► ESP32 mqttTask ──cmdQ──► safetyTask
                                                                          │ 3. trùng cmd_id? hết hạn exp?
                                                                          │ 4. FSM quyết định (cooldown, cảm biến, LỖI...)
                                                                          │ 5. đặt đầu ra bơm
                                   Mosquitto ◄── ack (cmd_id, node, ok/rejected) ◄──┘
                                        │
API: ack đúng node + cmd_id + ok → "Đã xác nhận"; rejected → "Bị từ chối"
     quá 5 s không có ack → "Quá hạn"; ack đến sau đó → "Xác nhận muộn" (không gửi lại lệnh)
```

## 5.1 Trạng thái giao diện

Giao diện (`http://localhost:8090`) có 3 khối: **Máy trạng thái** (trạng thái FSM của node, cập nhật mỗi 0,5 s),
**Số đo mới nhất** (đọc DB Bài 5) và **Lịch sử lệnh** (mỗi lệnh một dòng, có `cmd_id`, người gửi, trạng thái).

**Bốn trạng thái của một lệnh** — mỗi trạng thái một màu nhãn riêng và một dòng giải thích:

| Nhãn | Màu | Khi nào hiển thị | Dòng chi tiết trên giao diện |
|---|---|---|---|
| Đang chờ | vàng | API đã publish, chưa có ack | `chờ ack… còn 3.2s` (đếm ngược 5 s) |
| Đã xác nhận | xanh lá | ack đúng `node01` + đúng `cmd_id` + `result=ok` | `ack lúc 00:40:10.013: ok — da bat bom (node: CHAY)` |
| Quá hạn | cam | 5 s không có ack | `không nhận được ack trong thời gian chờ — chưa xác nhận…` |
| Bị từ chối | đỏ | **(API)** token sai/thiếu quyền — HTTP 401/403, không có `cmd_id`; **(node)** ack `result=rejected` | `HTTP 403: tài khoản 'chi_xem' (viewer) không có quyền…` / `ack …: rejected — dang cooldown` |

Ngoài ra: ack đến **sau** khi đã quá hạn → nhãn "Xác nhận muộn"/"Từ chối muộn" (API ghi `ACK_CONFIRMED_LATE`),
không tự gửi lại lệnh mới.

**Không báo thành công trước ack:** nút bấm chỉ gửi yêu cầu; API trả **HTTP 202 "pending"** (đã nhận yêu cầu), không
trả "thành công". Dòng lệnh chỉ chuyển xanh khi bản tin ack đến. Trong log thật, khoảng cách giữa `PUBLISHED` và
`ACK_CONFIRMED` là 21–76 ms (một lần 350 ms) — trong khoảng đó giao diện hiện "Đang chờ".

**Trạng thái mất dữ liệu:**
- Số đo: nếu bản tin mới nhất trong DB cũ hơn 30 s → băng cam "Dữ liệu đã cũ: N giây chưa nhận bản tin mới…", số
  chuyển xám. Nếu bản tin mới nhất có `valid=false` → băng cam "Bản tin mới nhất không có giá trị đo (cảm biến trả lỗi).
  Đang hiện giá trị hợp lệ gần nhất lúc …" (đã gặp thật lúc 00:48:3x khi DHT trả NaN).
- Máy trạng thái: quá 3 s không có bản tin `state` → dòng trên cùng chuyển cam "Ngưng nhận trạng thái N s — hình bên dưới
  là trạng thái CŨ", khung mờ đi và đồng hồ đếm ngược **dừng lại** (không tự chạy tiếp như thể bơm vẫn đang chạy).
  Broker báo LWT `offline` → "ESP32 OFFLINE".
- Hai cảnh báo trên chỉ nói "chưa nhận dữ liệu mới", không kết luận riêng thiết bị đã mất kết nối.

**Vì sao "quá hạn" không có nghĩa là thiết bị đã tắt:** quá hạn chỉ có nghĩa là *API chưa nhận được xác nhận* trong 5 s.
Lệnh có thể (a) chưa tới node (node mất điện/mất WiFi, broker gián đoạn), (b) đã tới và node **đã thực thi** nhưng ack bị
mất hoặc đến chậm trên đường về, hoặc (c) node đang bận. Ở trường hợp (b) bơm có thể đang chạy dù giao diện báo quá hạn.
Vì vậy giao diện ghi "chưa xác nhận — không có nghĩa là bơm đã tắt hay đã bật", không đổi thành "thất bại", không tự gửi
lại. Muốn biết thật thì xem trạng thái FSM do node gửi về (khối Máy trạng thái) khi node kết nối lại. Thêm nữa, mỗi lệnh có
hạn hiệu lực `exp` = 10 s: node nối lại sau đó sẽ từ chối lệnh cũ (`lenh het han`) chứ không thực thi muộn.

Ack chỉ xác nhận **đầu ra điều khiển** của node (FSM vào CHAY, PWM đã bật), chưa chứng minh bơm có lưu lượng nước — mô
hình chưa có cảm biến lưu lượng.

## 5.2 Kết quả 3 ca thử

### Ca 1 — Lệnh thành công (cơ cấu thật)
Lệnh ON `cmd_id=45a772b12157` lúc 00:40:09.954 → node vào CHAY, bơm chạy → ack `ok (da bat bom)` → API
`ACK_CONFIRMED` sau **64 ms** (xem `log_cmd_ack.txt`):
```
[API ] 00:40:09.954 | PUBLISHED      | cmd_id=45a772b12157 | cmd=ON user=van_hanh qos=1 retain=False exp=1797529219
[NODE] 00:40:10.018 | [136138] CMD: ON id=45a772b12157
[NODE] 00:40:10.018 | [136139] -> CHAY (duty=90%, toi da 20 s)
[NODE] 00:40:10.019 | [136139] ACK 45a772b12157: ok (da bat bom)
[API ] 00:40:10.013 | ACK_CONFIRMED  | cmd_id=45a772b12157 | result=ok node_state=CHAY rtt_ms=64
```
Bơm tự dừng sau 20 s (`00:40:30 -> DUNG (het gio)`). Lệnh OFF `88451057c202` lúc đang chạy cũng được xác nhận sau 45 ms
(`-> DUNG (lenh OFF)`). Tổng cộng trong buổi thử: 19 lệnh `ACK_CONFIRMED`, RTT 21–76 ms (một lần 350 ms).

**Node từ chối vì an toàn** (hiển thị "Bị từ chối (node)", không phải "thành công"):
| cmd_id | Lệnh | Lý do node trả về |
|---|---|---|
| `85b98b819477` (+3 lệnh nữa) | ON khi bơm đang chạy | `dang CHAY, khong gia han` — không cộng thêm thời gian chạy |
| `ad23ab29fe26` | ON ngay sau khi hết giờ | `dang cooldown` (còn 4980 ms) |
| `8b7628938f32` | ON khi DHT trả NaN | `cam bien khong hop le` |

### Ca 2 — Không có ack (quá hạn)
*(điền sau khi chạy: rút nguồn ESP32, bấm ON)*
```
... dán log_timeout.txt ...
```
Giao diện chuyển "Đang chờ" → "Quá hạn" sau ... s (đúng `ACK_TIMEOUT=5`). Không có dòng `ACK_*` nào cho cmd_id này;
khi cắm lại ESP32, lệnh không được thực thi vì đã quá `exp` (10 s).

### Ca 3 — Tài khoản không có quyền
Gọi **thẳng API** bằng PowerShell `Invoke-RestMethod` (không qua giao diện), hành động bị thử: `POST /api/cmd {"cmd":"ON"}`.

| Vai | Token | Phản hồi API | Log API |
|---|---|---|---|
| `chi_xem` (viewer) | token chỉ xem hợp lệ | **HTTP 403** — "tài khoản 'chi_xem' (viewer) không có quyền điều khiển" | `00:49:34.240 DENIED_403 … role=viewer … published=NO` |
| (không xác định) | token bịa | **HTTP 401** — "token không hợp lệ — lệnh KHÔNG được gửi" | `00:49:39.978 DENIED_401 … published=NO` |

Bằng chứng node không thực thi (`log_denied.txt`): (1) cả hai dòng đều `published=NO`, không có `cmd_id`, không có dòng
`PUBLISHED` nào trong `cmd_ack_log.txt` từ 00:48:42 đến hết; (2) `node_log.txt` từ 00:49:30 đến 00:49:44 chỉ có dòng
`DHT` và `HB … state=DUNG` — **không có dòng `CMD:`**, FSM vẫn ở DUNG. (Trước đó, 00:39:22–00:39:30 có 5 lần `DENIED_401`
khi giao diện chưa nhập token — cũng bị chặn như vậy.)

**Vì sao ẩn nút trên giao diện không thay thế được kiểm quyền phía server:** giao diện chỉ là một cách gọi API; ai biết
địa chỉ API đều có thể gửi HTTP trực tiếp (PowerShell, curl, Postman, script) mà không cần mở trang — chính ca thử này đã
làm vậy. Nút bị ẩn chỉ ẩn trên trình duyệt của người dùng, có thể bật lại bằng DevTools. Chỉ server mới là chỗ mọi yêu cầu
bắt buộc phải đi qua, nên kiểm quyền phải đặt ở API, **trước** khi publish xuống broker — nếu không, lệnh đã tới node rồi
thì chặn ở đâu cũng muộn. (Hạn chế còn lại: broker MQTT dùng chung tài khoản `nhom01`; ai có mật khẩu MQTT vẫn publish
thẳng vào `nhom01/node01/cmd` được — cần ACL theo topic trên Mosquitto để chặn tầng này.)

### Quan sát thêm khi thử
- Ack đến API trước dòng log `CMD:` của node vài ms: node gửi ack trước khi gửi log (hai topic khác nhau), nên khi truy vết
  phải sắp theo nhịp `millis()` trong ngoặc vuông của node, không theo giờ API nhận.
- DHT22 thỉnh thoảng trả số sai nhưng "hợp lệ" (`T=-11.8C H=32.x`, khoảng mỗi 1 phút) ngoài các lần NaN — có thể do dây
  tín hiệu/điện trở kéo lên; FSM không bắt được vì -11.8 °C vẫn là số. Cần kiểm tra lại phần cứng cảm biến.

## 5.3 Đóng góp cá nhân
... (tự viết: việc em tự làm — nạp firmware, chạy thử 3 ca, sửa lỗi biên dịch, tách log; dẫn link commit; ghi rõ phần code
khung được hỗ trợ bởi trợ lý AI (Claude)) ...
