# Truy vấn mẫu

Thời gian lưu dạng epoch giây (UTC) trong cột `rx_time` (giờ service nhận).

## 1. Toàn bộ bản ghi của node01 trong 1 giờ gần nhất
```sql
SELECT device_id, boot_id, seq, datetime(rx_time, 'unixepoch', 'localtime') AS rx, temp, hum, quality
FROM telemetry
WHERE device_id = 'node01'
  AND rx_time >= CAST(strftime('%s','now') AS REAL) - 3600
ORDER BY rx_time;
```

## 2. Khoảng cố định T0/T1 (dùng để đối chiếu restart)
```sql
SELECT device_id, boot_id, seq, temp, hum, quality
FROM telemetry
WHERE device_id = 'node01'
  AND rx_time >= strftime('%s', '2026-12-18 09:00:00', 'utc')
  AND rx_time <  strftime('%s', '2026-12-18 09:30:00', 'utc')
ORDER BY rx_time, boot_id, seq;
```

## 3. Thống kê chất lượng dữ liệu
```sql
SELECT quality, COUNT(*) FROM telemetry WHERE device_id='node01' GROUP BY quality;
SELECT reason, COUNT(*) FROM rejected GROUP BY reason;
SELECT COUNT(*) FROM duplicates;
```

## 4. Truy vấn "nặng" (thí nghiệm tải đồng thời)
```sql
SELECT CAST(rx_time/60 AS INT) AS minute, AVG(temp), AVG(hum), COUNT(*)
FROM telemetry GROUP BY minute ORDER BY AVG(temp) DESC;
```
