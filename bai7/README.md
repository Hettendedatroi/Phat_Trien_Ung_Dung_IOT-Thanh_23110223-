# Bài 7 — Thiết lập luật tự động
Họ tên: ... · MSSV: 23110223 · Nhóm: nhom01

## File trong repo này
- `rule/rule_engine.py` — code luật (logic quyết định thuần, không gọi mạng/DB)
- `rule/test_hysteresis.py` + `rule/test_hysteresis_result.txt` — thử dao động quanh ngưỡng (dữ liệu GIẢ LẬP, chạy đúng code luật)
- `api/server.py` — API Bài 6 + chạy luật mỗi 1 s + chế độ TỰ ĐỘNG/THỦ CÔNG + thủ công ghi đè
- `dashboard/index.html` — giao diện: khung Luật tự động (chế độ, trạng thái luật, log quyết định), nút "Giả lập LỖI"
- `firmware/firmware.ino` — firmware Bài 6 + lệnh `FAULTTEST <giây>` để thử ca node khóa an toàn + `boot_id` thật trong telemetry (tìm `BAI7`)
- `decision_log.txt` — log quyết định của luật (mỗi lần luật tác động / không tác động / đổi chế độ)
- `log_3cases.txt` — log ba ca thử trên mô hình
- `log_mode_switch.txt` — log thử chuyển tự động/thủ công và tranh chấp
- `cmd_ack_log.txt`, `node_log.txt` — log API và log node (truy vết từng lệnh của luật theo cmd_id)

## Cách chạy
1. Broker (`bai4`), service ghi DB Bài 5 (`bai5\ingest\ingest_service.py`) đang chạy; nạp `bai7/firmware/firmware.ino`.
2. Trong thư mục `bai7` (PowerShell):
```powershell
$env:MQTT_HOST="localhost"; $env:MQTT_USER="nhom01"; $env:MQTT_PASS="<mật khẩu>"
$env:OPERATOR_TOKEN="<token vận hành>"; $env:VIEWER_TOKEN="<token chỉ xem>"; $env:PYTHONUTF8="1"
$env:RULE_T_ON="25.0"      # ngưỡng bật (°C) — chọn trên nhiệt độ phòng ~1–2 °C để thử được bằng cách áp tay vào DHT
py api\server.py
```
3. Mở http://localhost:8090, đăng nhập, bấm **Chuyển TỰ ĐỘNG** (server luôn khởi động ở THỦ CÔNG).

Tham số luật (biến môi trường, mặc định): `RULE_T_ON=30`, `RULE_HYST=0.5`, `RULE_N=3`, `RULE_RUN_S=10`,
`RULE_STALE_S=10`, `RULE_MIN_GAP_S=30`, `RULE_RETRY_S=15`, `OVERRIDE_S=60`.

## Luật
> **NẾU** 3 mẫu nhiệt độ mới nhất liên tiếp đều hợp lệ (`quality='ok'`, không null) **VÀ** đều > `T_ON`
> **VÀ** mẫu mới nhất không cũ quá 10 s **VÀ** đang chế độ TỰ ĐỘNG, không bị thủ công ghi đè **VÀ** đã nghỉ ≥ 30 s
> kể từ lần chạy trước → gửi **MỘT** lệnh `ON` (có `cmd_id`) → bơm chạy tối đa **10 s** rồi luật gửi `OFF`.

Điều kiện **dừng** (bất kỳ):
| Điều kiện | Loại |
|---|---|
| Đã chạy 10 s (`RULE_RUN_S`) — không gửi `ON` lặp để kéo dài | theo thời gian (giống Bài 3) |
| Mẫu mới nhất null/missing/suspect, hoặc cũ hơn 10 s | dữ liệu không hợp lệ / đã cũ |
| 3 mẫu liên tiếp < `T_OFF = T_ON − 0.5 °C` | đã đạt (dải trễ) |
| Chuyển sang THỦ CÔNG | luật tắt bơm mà nó đã bật |

Ngoài ra node vẫn giữ giới hạn riêng của Bài 3: tối đa 20 s, cooldown 5 s, cảm biến NaN → LỖI.
Mô hình không có cảm biến mưa (`rain=null`, `PIN_RAIN=-1`) nên luật không dùng điều kiện mưa.

## 5.1 Luật và vị trí ra quyết định

```
      SERVER (laptop)                                   │        NODE ESP32 (mô hình)
                                                        │
DB Bài 5 ──5 mẫu mới nhất──► rule_engine.py             │
(ingest)                     "có NÊN bật không?"        │
                              │ ON/OFF (người gửi =     │
                              ▼   luat_tu_dong)         │
người vận hành ─ON/OFF─► API: kiểm quyền, chế độ,  ─cmd_id─► Mosquitto ─► safetyTask: FSM DỪNG/CHẠY/LỖI
                         ghi đè, tạo cmd_id             │                 "có ĐƯỢC PHÉP bật không?"
                              ▲                         │                 - đang LỖI / cooldown / cảm biến NaN → TỪ CHỐI
                              └────────── ack (ok / rejected + lý do) ◄── - tối đa 20 s → tự TẮT
                                                        │                 → chân PWM bơm (chỉ FSM chạm vào)
```

- **Server quyết định "có nên"**: luật cần dữ liệu lịch sử (3 mẫu liên tiếp, độ cũ), chế độ, ai đang ra lệnh —
  những thứ chỉ server có. Luật không chạm vào tải; nó chỉ là MỘT nguồn lệnh, đi cùng đường lệnh có `cmd_id` + ack
  của Bài 6.
- **Node quyết định "có được phép"**: FSM trong `safetyTask` (ưu tiên cao nhất, chu kỳ 20 ms, không gọi mạng) là
  nơi DUY NHẤT bật chân PWM. Mọi lệnh — thủ công hay tự động — đều vào `cmdQ` và qua `updateState()`.
- Luật **không đoán thay node**: dù server thấy node đang LỖI qua topic `state`, luật vẫn để node trả lời (thông tin ở
  server có thể cũ 0,5 s). Node từ chối → ack `rejected` → luật ghi "BỊ CHẶN" và chờ 15 s mới thử lại (không spam).

**Vì sao đúng hơn là để luật điều khiển thẳng tải:**
1. *Mất mạng*: nếu server bật bơm rồi mất kết nối, chỉ node mới tắt được bơm đúng hạn (20 s). Luật ở server không
   thể đảm bảo dừng khi chính nó không liên lạc được.
2. *Một chỗ giữ an toàn*: nếu luật đi thẳng xuống tải, mỗi nguồn lệnh (luật, nút thủ công, sau này app điện thoại...)
   phải tự cài lại cooldown, giới hạn thời gian, khóa LỖI — chỉ cần một nguồn quên là vượt an toàn. Đặt ở node thì
   mọi nguồn đều bị giới hạn như nhau.
3. *Phản ứng nhanh*: cảm biến NaN được node phát hiện trong ≤ 2 s và tắt bơm trong 20 ms; vòng server
   (telemetry → DB → luật 1 s → MQTT) chậm hơn nhiều giây.
4. *Lỗi phần mềm phía server* (luật sai ngưỡng, vòng lặp gửi ON liên tục) không thể làm bơm chạy quá 20 s hay chạy khi
   đang LỖI.

**Quy tắc ưu tiên nguồn lệnh:**
1. FSM node luôn có quyền cuối (LỖI/cooldown/cảm biến lỗi/giới hạn 20 s).
2. THỦ CÔNG: luật không gửi lệnh nào, chỉ ghi log "luật tạm dừng".
3. TỰ ĐỘNG + người vận hành gửi ON/OFF/PWM → **thủ công ghi đè 60 s**: luật tạm dừng; nếu luật đang chạy bơm thì luật
   "bàn giao" (không gửi thêm lệnh). Hết 60 s → tự quay lại TỰ ĐỘNG và chỉ bật khi thấy dữ liệu **mới** đủ điều kiện.
4. OFF luôn được chấp nhận ở mọi chế độ.
5. Đổi chế độ không gửi gì xuống node → không dùng được để bỏ khóa LỖI. Chỉ tài khoản operator được đổi chế độ.

## 5.2 Kết quả 3 ca thử và dao động quanh ngưỡng

### Ba ca thử trên mô hình (`log_3cases.txt` — dữ liệu THẬT, 2026-12-18)
Ngưỡng thử `RULE_T_ON=25.0` (phòng ~22 °C, làm nóng DHT22 bằng tay để vượt ngưỡng).

| Ca | Kịch bản | Kết quả quan sát |
|---|---|---|
| **Chưa đủ** — dưới ngưỡng | 3 mẫu 22.0 °C, dữ liệu hợp lệ | 01:31:19 `KHÔNG CHẠY \| chưa đủ 3 mẫu liên tiếp > 25.0°C`, không có lệnh nào được gửi |
| **Chưa đủ** — dữ liệu null | Rút dây DATA DHT22 → `temp=null`, `valid=false` | 01:31:47 `KHÔNG CHẠY \| mẫu mới nhất không hợp lệ (quality=missing, temp=null)` |
| **Chưa đủ** — dữ liệu cũ | Sau khi ESP32 khởi động lại, DB không có bản tin mới 10–30 s | 01:32:24–01:32:44 `KHÔNG CHẠY \| dữ liệu cũ 10s/20s/30s > 10s` |
| **Đủ điều kiện** | 3 mẫu 25.3 → 25.9 → 26.1 °C, node DỪNG | 01:33:09 `KÍCH HOẠT` → ack `ok` sau 60 ms → node `-> CHAY` (bơm chạy) → 01:33:20 `DỪNG \| đã chạy 11.0s >= 10s` → node `-> DUNG (lenh OFF)` |
| **Đang khóa** (3a, đã thử) | Bấm "Giả lập LỖI 20 s" lúc luật đang chạy bơm | 01:33:57 node `-> LOI`, bơm tắt tại node; 01:33:58 luật `NODE DỪNG … không gửi lệnh`; luật chỉ bật lại 01:34:28 sau khi node đã tự về DỪNG (01:34:17) |
| **Đang khóa** (3b) | Luật gửi BẬT trong lúc node đang LỖI | **Chưa thử — bổ sung sau.** Kỳ vọng: `KÍCH HOẠT … node=LOI` → `BỊ CHẶN \| node từ chối: dang LOI`, bơm không chạy |

Trong cả buổi thử, luật gửi 5 lệnh ON + 4 lệnh OFF (người gửi `luat_tu_dong`; lần chạy 01:33:50 không cần OFF vì node tự dừng do LỖI), tất cả đều có ack `ok`, RTT 37–76 ms. Mỗi lần
bật đúng **một** lệnh ON, không có ON lặp; khoảng cách giữa hai lần luật bật ≥ 30 s (01:33:09 → 01:33:50 → 01:34:28 →
01:35:09).

**Phát hiện khi thử — mất dữ liệu sau khởi động lại:** ESP32 khởi động lại 2 lần trong cùng một phút (01:31:44 và
01:32:20). `boot_id` của Bài 5 được **ước lượng** theo phút (`round((giờ nhận − uptime)/60)`) nên hai lần trùng nhau;
`seq` đếm lại từ 1 → ingest coi ~13 bản tin đầu là "trùng" và bỏ (đây đúng là hạn chế đã ghi trong README Bài 5).
Luật xử lý an toàn (thấy dữ liệu cũ → không bật). Đã sửa tận gốc: firmware Bài 7 gửi `boot_id` ngẫu nhiên
(`esp_random()`) mỗi lần khởi động; ingest Bài 5 dùng trường này khi có.

### Dao động quanh ngưỡng (`rule/test_hysteresis_result.txt` — DỮ LIỆU GIẢ LẬP)
Chạy đúng `rule_engine.py` với đồng hồ giả, node giả có FSM Bài 3 (20 s, cooldown 5 s), ngưỡng 32,0 °C, 600 s,
mỗi 2 s một mẫu.

**Kịch bản 1 — nhiệt độ nhảy ngẫu nhiên 31,9 / 32,0 / 32,1 °C** (96/301 mẫu > 32,0):

| Tham số | Lệnh ON | Bơm bật thật | Đổi trạng thái bơm | Khoảng ngắn nhất giữa 2 lần đổi |
|---|---|---|---|---|
| A. Ngây thơ: > 32 bật, < 32 tắt | 88 | 44 | 88 | 1,0 s |
| B. + dải trễ 0,5 °C | 41 | 21 | 41 | 5,0 s |
| C. + 3 mẫu liên tiếp + chạy tối đa 10 s | 5 | 5 | 10 | 10,0 s |
| **D. + nghỉ tối thiểu 30 s (chọn)** | **5** | **5** | **10** | **10,0 s** |

**Kịch bản 2 — nóng thật kéo dài, 32,6 °C suốt 600 s:**

| Tham số | Lệnh ON | Bơm bật thật | Đổi trạng thái bơm |
|---|---|---|---|
| C. (không nghỉ tối thiểu) | 46 | 23 | 46 |
| **D. + nghỉ tối thiểu 30 s (chọn)** | **15** | **15** | **30** |

**Giải thích tham số:**
- A bật/tắt **88 lần trong 10 phút**, hai lần đổi cách nhau chỉ 1 s — đúng bẫy relay/bơm hao mòn. Một nửa số lệnh ON
  còn bị node từ chối vì cooldown.
- **Dải trễ 0,5 °C** (B) bỏ được phần "tắt" lặp: dao động ±0,1 °C không bao giờ xuống dưới 31,5 °C. Nhưng bơm lại
  chạy tới giới hạn 20 s của node rồi bật lại ngay → vẫn 41 lần ON. Trễ 0,5 °C lớn hơn biên độ nhiễu của DHT22
  (±0,1 °C khi ổn định, xem log Bài 5).
- **3 mẫu liên tiếp** (≈ 6 s) lọc nhiễu: xác suất 3 mẫu ngẫu nhiên cùng > 32,0 là thấp, nên chỉ còn 5 lần kích hoạt.
  Nó cũng chặn các mẫu sai lẻ của DHT22 (log thật có `T=-11.8C` xuất hiện đơn lẻ). **Chạy tối đa 10 s** giữ một lần
  bật = đúng một lệnh ON.
- **Nghỉ tối thiểu 30 s** cần cho kịch bản 2: khi trời nóng thật, không có nó luật bật lại ngay sau khi tắt, đâm vào
  cooldown của node (46 lệnh ON, 23 bị từ chối); có nó thì chu kỳ đều 10 s chạy / 30 s nghỉ, không lệnh nào bị từ chối.
- Kết luận: với **T_ON trễ 0,5 °C + 3 mẫu + chạy 10 s + nghỉ 30 s** thì luật không còn bật/tắt liên tục; khoảng cách
  ngắn nhất giữa hai lần đổi trạng thái là 10 s (bằng thời gian chạy), giữa hai lần bật ≥ 40 s.

### Chuyển tự động/thủ công (`log_mode_switch.txt` — dữ liệu THẬT)
| Thử | Kết quả |
|---|---|
| Khởi động | Server ở THỦ CÔNG, luật chỉ ghi "luật tạm dừng" |
| TỰ ĐỘNG + bấm ON tay (01:35:24) | `GHI ĐÈ \| luật tạm dừng 60s`; lệnh ON tay vẫn qua FSM và bị node **từ chối vì cooldown** |
| Trong lúc ghi đè (01:35:24–01:36:08) | Nhiệt độ 40.0 → 35.0 °C (> 25 °C) nhưng luật **không gửi lệnh nào** → không có hai nguồn tranh chấp |
| Chuyển THỦ CÔNG khi luật đang chạy bơm (01:36:32) | 01:36:33 `DỪNG \| chuyển sang THỦ CÔNG -> luật tắt bơm mà nó đã bật` → node `-> DUNG` |
| Hết 60 s ghi đè → quay lại TỰ ĐỘNG | **Chưa thử — bổ sung sau** (lần thử đã chuyển THỦ CÔNG trước khi hết 60 s) |

## 5.3 Đóng góp cá nhân
...
