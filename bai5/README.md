# Bài 5 — Lưu và phân tích dữ liệu
Họ tên: ... · MSSV: 23110223 · Nhóm: nhom01

## File trong repo này
- `ingest/ingest_service.py` — subscribe MQTT `nhom01/+/telemetry`, kiểm dữ liệu, ghi SQLite
- `ingest/requirements.txt` — thư viện cần cài (paho-mqtt, numpy, matplotlib)
- `schema.sql` — định nghĩa bảng `telemetry`, `rejected`, `duplicates`
- `queries.md` — truy vấn mẫu bằng SQL
- `query_timerange.py` — truy vấn theo thiết bị/khoảng thời gian, vẽ biểu đồ
- `send_test_messages.py` — gửi bản tin THỬ (thiết bị `test01`) để kiểm quy tắc kiểm dữ liệu
- `load_test.py` — thí nghiệm tải đồng thời
- `chart.png` — biểu đồ từ truy vấn
- `log_before_restart.txt` / `log_after_restart.txt` / `restart_log.txt` — log truy vấn trước/sau restart
- `load_test_result.txt` — kết quả thí nghiệm tải

## Cách chạy lại (Windows PowerShell, đứng trong thư mục `bai5`)
```powershell
py -m pip install -r ingest\requirements.txt
$env:MQTT_HOST="localhost"; $env:MQTT_USER="nhom01"; $env:MQTT_PASS="<mật khẩu>"
$env:PYTHONUTF8="1"
py ingest\ingest_service.py                                         # cửa sổ 1, chạy liên tục
py query_timerange.py --device node01 --last-hours 1 --plot chart.png   # cửa sổ 2
py load_test.py --baseline 120 --load 120
```
Broker Mosquitto chạy bằng `docker compose up -d` trong thư mục `bai4`.
Database: file `data/greenhouse.db` (SQLite, chế độ WAL). Thư mục `data/` không commit lên repo.

**Nguồn dữ liệu:** toàn bộ số đo của `node01` là dữ liệu thật từ ESP32 + DHT22 trên mô hình
(firmware Bài 4, gửi mỗi 2 s). Các bản tin của thiết bị `test01` là bản tin THỬ do em tự gửi bằng
`send_test_messages.py` để kiểm quy tắc từ chối/trùng — không phải số đo thật.

## Sơ đồ kiến trúc (cập nhật từ Bài 4)
```
ESP32 node01 ──MQTT──► Mosquitto (Docker, bai4) ──┬──► Dashboard web (Bài 4)
 (DHT22, 2 s/bản tin)                              │
                                                   └──► ingest_service.py ──GHI──► SQLite data/greenhouse.db (WAL)
                                                         (tiến trình 1, kết nối ghi riêng)            ▲
                                                                                                       │ ĐỌC (read-only)
                                              query_timerange.py / load_test.py (tiến trình 2, kết nối đọc riêng)
```

## 4.1 Quy tắc kiểm dữ liệu

Cấu trúc bản ghi (khớp payload Bài 4): `device_id, ts, seq, temp, hum, rain, unit, valid` (+ `state`).
Service lưu thêm `boot_id`, `rx_time` (giờ nhận), `quality`, `write_ms`.

| Trường hợp | Ví dụ | Xử lý |
|---|---|---|
| **Sai schema / sai định dạng** | không phải JSON; thiếu `seq`; `temp` là chữ | **Từ chối**, không vào bảng `telemetry`; lưu vào bảng `rejected` kèm lý do |
| **Thiếu giá trị hợp lệ** | `valid=false`, `temp=null`, `hum=null` (DHT trả NaN) | **Nhận**, lưu `temp/hum = NULL`, `quality='missing'` — không đổi thành 0 |
| **Ngoài dải hợp lý** | temp < −40 hoặc > 100 °C, hum ngoài 0–100 % | **Nhận nguyên giá trị**, `quality='suspect'` — không tự sửa |
| **Trùng** | cùng `(device_id, boot_id, seq)` | **Giữ bản ĐẦU TIÊN** (`INSERT OR IGNORE`), bản sau ghi vào bảng `duplicates` |

**Khóa trùng:** `ts` của node là `millis()` (uptime), quay về 0 mỗi lần ESP32 khởi động lại nên không
dùng `device_id + ts` làm khóa được. Khóa là `device_id + boot_id + seq`. Firmware Bài 4 chưa gửi
`boot_id`, nên service ước lượng: `boot_id = round((giờ nhận − ts/1000) / 60)` (thời điểm node khởi
động, làm tròn phút). Hạn chế: nếu bản tin trễ mạng làm phép làm tròn lệch sang phút bên cạnh thì có thể
không bắt được trùng; cách triệt để là firmware gửi `boot_id` ngẫu nhiên (`esp_random()`) lúc khởi động.

**Bản ghi hợp lệ (dữ liệu thật, trích `log_before_restart.txt`):**
```
node01,est-29958764,115,2026-12-17 23:48:01,24.7,62.6,ok
```
**Bản ghi thiếu giá trị (dữ liệu thật, cảm biến DHT trả NaN):**
```
node01,est-29958764,167,2026-12-17 23:49:46,None,None,missing
```
→ Vẫn đúng schema (có đủ trường, `valid=false`, `temp/hum=null`) nên được **lưu**, chỉ thiếu giá trị đo.

**Bản ghi bị từ chối (bản tin thử, `send_test_messages.py`):**
```
payload: {"device_id": "test01", "ts": 5000, "temp": 25.0, "hum": 60.0, "rain": null, "unit": "C", "valid": true, ...}
TỪ CHỐI: schema: thiếu trường 'seq'
```
→ Thiếu trường bắt buộc `seq` = **sai schema**: không xác định được bản ghi (không kiểm trùng được) nên
từ chối, không ghi vào bảng dữ liệu. Khác với bản ghi "thiếu giá trị" ở trên: bản đó đúng cấu trúc, chỉ
là cảm biến không đo được.

## 4.2 Kết quả truy vấn trước/sau restart

Truy vấn (khoảng thời gian CỐ ĐỊNH, không dùng "1 giờ gần nhất"):
```powershell
py query_timerange.py --device node01 --t0 "2026-12-17 23:48:00" --t1 "2026-12-17 23:56:00"
```
```sql
SELECT device_id, boot_id, seq, rx_time, temp, hum, quality, note FROM telemetry
WHERE device_id = 'node01' AND rx_time >= T0 AND rx_time < T1 ORDER BY rx_time, boot_id, seq
```
Quy trình: chạy truy vấn lúc 23:59:54 → `log_before_restart.txt`; dừng `ingest_service.py` (Ctrl+C),
chờ ~30 s, chạy lại; chạy đúng truy vấn đó lúc 00:02:58 → `log_after_restart.txt`.

| | Trước restart (23:59:54) | Sau restart (00:02:58) |
|---|---|---|
| Số bản ghi | 240 | 240 |
| Theo quality | ok 218, missing 22 | ok 218, missing 22 |
| seq đầu → cuối | 115 → 354 | 115 → 354 |
| SHA256 (khóa + giá trị) | `4ac5c5160e8715c9` | `4ac5c5160e8715c9` |

`fc.exe` chỉ báo khác dòng đầu (`# Chạy lúc ...`) do hai lần chạy ở hai thời điểm khác nhau.

**Giải thích vì sao khớp:** mỗi bản ghi được `commit` vào file SQLite ngay khi nhận, nên dữ liệu nằm trên
đĩa chứ không nằm trong bộ nhớ của service; tắt service không làm mất gì. T1 (23:56:00) đã qua trước lần
truy vấn đầu, nên bản ghi mới đến trong lúc làm thí nghiệm không rơi vào cửa sổ → hai lần truy vấn phải
trả về đúng cùng một tập. Đối chiếu bằng số bản ghi và mã SHA256 tính trên `(device_id, boot_id, seq,
temp, hum)` của từng dòng → khớp cả khóa lẫn giá trị.

## 4.3 Thí nghiệm tải đồng thời

**Pipeline xử lý null, trùng, đến muộn:**
- **Null:** `temp/hum = null` (valid=false) được lưu là NULL với `quality='missing'`. Trong cửa sổ
  T0–T1 có 22/240 bản ghi missing (cảm biến DHT chập chờn khoảng 23:49:46–23:50:58). Trên `chart.png`
  các điểm này là vạch cam, đường đồ thị bị ngắt chứ không bị kéo về 0.
- **Trùng:** khóa `(device_id, boot_id, seq)` + `INSERT OR IGNORE` → giữ bản đầu tiên, bản lặp ghi vào
  bảng `duplicates` (kiểm bằng bản tin thử số 7 của `send_test_messages.py`).
- **Đến muộn:** khóa không dựa vào thời gian, nên bản tin đến muộn (vd. firmware giữ trong hàng đợi
  10 bản khi mất MQTT rồi gửi bù) vẫn được ghi đúng, không bị coi là trùng. Hạn chế: trục thời gian là
  giờ nhận (`rx_time`), nên bản đến muộn được vẽ ở thời điểm nhận chứ không phải thời điểm đo; muốn đúng
  phải đồng bộ đồng hồ node (NTP) và gửi giờ đo thật.

**Thí nghiệm:** `load_test.py` — 120 s không tải, rồi 120 s có 2 luồng chạy liên tục truy vấn nặng
(quét toàn bảng × 50, `AVG` theo phút, `ORDER BY`), trong khi `ingest_service.py` vẫn ghi dữ liệu thật.
Truy vấn nặng chạy 11 353 lần (trung vị 22 ms, tối đa 32 ms).

| | Bản ghi / phút | write_ms trung vị | write_ms p95 | write_ms max | Khoảng cách max giữa 2 bản ghi |
|---|---|---|---|---|---|
| Không tải | 30.0 (60 bản) | 0.23 ms | 0.33 ms | 0.45 ms | 2.07 s |
| Có tải | 30.0 (60 bản) | 0.27 ms | 4.54 ms | 4.86 ms | 2.12 s |

(`write_ms` = thời gian từ lúc service nhận bản tin tới lúc commit xong vào DB.)

**Kết luận:** có ảnh hưởng nhỏ ở phần đuôi — p95 độ trễ ghi tăng từ 0.33 ms lên 4.54 ms (do tranh CPU/
đĩa với truy vấn nặng) — nhưng **không ảnh hưởng tới việc thu dữ liệu**: tần suất ghi giữ đúng
30 bản/phút, không mất bản ghi, khoảng cách giữa các bản ghi vẫn ~2 s, và độ trễ tối đa < 5 ms là rất nhỏ so
với chu kỳ gửi 2 000 ms. Điều kiện thử: 1 node, 1 bản tin/2 s, bảng vài trăm bản ghi, laptop cá nhân.

**Cách tách tải đã áp dụng:** (1) service ghi và chương trình đọc chạy ở **hai tiến trình riêng**, mỗi
bên **một kết nối DB riêng** (bên đọc mở ở chế độ chỉ đọc `mode=ro`); (2) SQLite bật **WAL** nên người đọc
không chặn người ghi; (3) có index `(device_id, rx_time)` cho truy vấn theo thiết bị/thời gian. Nếu tải
lớn hơn (nhiều node, bảng hàng triệu dòng), có thể chuyển sang PostgreSQL, tách bản sao chỉ đọc, hoặc
gom ghi theo lô.

## 4.4 Đóng góp cá nhân
... (tự viết: việc em tự làm, dẫn link commit cụ thể; ghi rõ phần nào có hỗ trợ và hỗ trợ từ đâu) ...
