-- Bài 5 — schema SQLite (chạy tự động bởi ingest_service.py, hoặc: sqlite3 data/greenhouse.db < schema.sql)
PRAGMA journal_mode = WAL;      -- cho phép đọc song song khi đang ghi

-- Bản ghi đã qua kiểm tra schema (hợp lệ, thiếu giá trị, hoặc nghi ngờ)
CREATE TABLE IF NOT EXISTS telemetry (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  TEXT    NOT NULL,
    boot_id    TEXT    NOT NULL,          -- mã lần khởi động (ts của node là millis/uptime nên cần thêm khóa này)
    seq        INTEGER NOT NULL,          -- số thứ tự mẫu trong 1 lần khởi động
    ts_dev_ms  INTEGER NOT NULL,          -- ts gốc từ node = millis() (uptime, KHÔNG phải giờ lịch)
    rx_time    REAL    NOT NULL,          -- giờ service nhận bản tin (epoch giây, UTC) -> dùng làm trục X
    temp       REAL,                      -- NULL = thiếu giá trị (không đổi thành 0)
    hum        REAL,
    rain       INTEGER,
    unit       TEXT    NOT NULL,
    valid      INTEGER NOT NULL,          -- cờ valid do node gửi (1/0)
    quality    TEXT    NOT NULL,          -- 'ok' | 'missing' | 'suspect'
    note       TEXT,                      -- lý do suspect/missing
    write_ms   REAL,                      -- thời gian từ lúc nhận tới lúc commit xong (đo tải đồng thời)
    raw        TEXT    NOT NULL,
    UNIQUE (device_id, boot_id, seq)      -- định nghĩa "trùng"; INSERT OR IGNORE => GIỮ BẢN ĐẦU TIÊN
);
CREATE INDEX IF NOT EXISTS idx_tel_dev_time ON telemetry (device_id, rx_time);

-- Bản tin bị từ chối (sai JSON / sai schema) — vẫn lưu để giải thích trong README
CREATE TABLE IF NOT EXISTS rejected (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    rx_time  REAL NOT NULL,
    topic    TEXT NOT NULL,
    reason   TEXT NOT NULL,
    raw      TEXT NOT NULL
);

-- Bản tin trùng (bị bỏ qua) — đếm để trả lời câu 4.3
CREATE TABLE IF NOT EXISTS duplicates (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    rx_time   REAL NOT NULL,
    device_id TEXT, boot_id TEXT, seq INTEGER,
    raw       TEXT NOT NULL
);
