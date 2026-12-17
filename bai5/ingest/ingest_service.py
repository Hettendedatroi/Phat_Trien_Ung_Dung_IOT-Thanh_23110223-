"""
Bài 5 — Service thu nhận: subscribe MQTT (topic Bài 4) -> kiểm dữ liệu -> ghi SQLite (bền).

Chạy (PowerShell):
    pip install -r ingest/requirements.txt
    $env:MQTT_HOST="localhost"; $env:MQTT_USER="nhom01"; $env:MQTT_PASS="..."
    python ingest/ingest_service.py
DB mặc định: data/greenhouse.db (đổi bằng biến DB_PATH)
"""
import json
import os
import sqlite3
import sys
import time
import uuid

import paho.mqtt.client as mqtt

BROKER = os.environ.get("MQTT_HOST", "localhost")
PORT = int(os.environ.get("MQTT_PORT", "1883"))
USER = os.environ.get("MQTT_USER", "nhom01")
PASSWORD = os.environ.get("MQTT_PASS")
TOPIC = os.environ.get("MQTT_TOPIC", "nhom01/+/telemetry")
DB_PATH = os.environ.get("DB_PATH", os.path.join("data", "greenhouse.db"))
SCHEMA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "schema.sql")

TEMP_RANGE = (-40.0, 100.0)   # ngoài dải -> 'suspect', KHÔNG tự sửa
HUM_RANGE = (0.0, 100.0)
REQUIRED = {"device_id": str, "ts": int, "seq": int, "unit": str, "valid": bool}


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate(p, rx_time):
    """Trả (row_dict, None) nếu nhận, (None, lý_do) nếu từ chối."""
    if not isinstance(p, dict):
        return None, "schema: payload không phải object JSON"
    for k, t in REQUIRED.items():                      # 1. thiếu trường bắt buộc -> từ chối
        if k not in p:
            return None, f"schema: thiếu trường '{k}'"
        if not isinstance(p[k], t) or (t is int and isinstance(p[k], bool)):
            return None, f"schema: '{k}' sai kiểu"
    for k in ("temp", "hum"):                           # trường giá trị phải có mặt: số hoặc null
        if k not in p:
            return None, f"schema: thiếu trường '{k}'"
        if p[k] is not None and not is_num(p[k]):
            return None, f"schema: '{k}' không phải số/null"
    if p.get("rain") is not None and not is_num(p["rain"]):
        return None, "schema: 'rain' không phải số/null"
    if p["valid"] and (p["temp"] is None or p["hum"] is None):
        return None, "schema: valid=true nhưng temp/hum = null (mâu thuẫn)"

    # 2. thiếu giá trị hợp lệ (cảm biến NaN) -> NHẬN, lưu NULL, đánh dấu 'missing'
    quality, notes = "ok", []
    if not p["valid"] or p["temp"] is None or p["hum"] is None:
        quality = "missing"
        notes.append("cảm biến không trả giá trị (valid=false)")
    else:
        # 3. ngoài dải hợp lý -> NHẬN nguyên giá trị, đánh dấu 'suspect'
        if not TEMP_RANGE[0] <= p["temp"] <= TEMP_RANGE[1]:
            quality = "suspect"; notes.append(f"temp={p['temp']} ngoài {TEMP_RANGE}")
        if not HUM_RANGE[0] <= p["hum"] <= HUM_RANGE[1]:
            quality = "suspect"; notes.append(f"hum={p['hum']} ngoài {HUM_RANGE}")

    boot_id = p.get("boot_id")
    if boot_id is None:
        # Firmware Bài 4 chưa gửi boot_id: ước lượng giờ khởi động = giờ nhận - uptime, làm tròn 60 s.
        # Nên sửa firmware gửi boot_id thật (xem hướng dẫn) để khóa trùng chắc chắn.
        boot_id = "est-%d" % round((rx_time - p["ts"] / 1000.0) / 60)
    return {
        "device_id": p["device_id"], "boot_id": str(boot_id), "seq": p["seq"],
        "ts_dev_ms": p["ts"], "rx_time": rx_time,
        "temp": p["temp"], "hum": p["hum"], "rain": p.get("rain"),
        "unit": p["unit"], "valid": int(p["valid"]),
        "quality": quality, "note": "; ".join(notes) or None,
    }, None


def open_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)          # kết nối GHI riêng của service
    with open(SCHEMA, encoding="utf-8") as f:
        db.executescript(f.read())
    db.execute("PRAGMA synchronous = NORMAL")
    return db


db = None
stats = {"ok": 0, "missing": 0, "suspect": 0, "rejected": 0, "dup": 0}


def on_connect(client, userdata, flags, rc, *args):
    if getattr(rc, "value", rc) == 0:
        client.subscribe(TOPIC, qos=1)
        print("Đã kết nối broker, subscribe", TOPIC)


def on_message(client, userdata, msg):
    rx = time.time()
    raw = msg.payload.decode("utf-8", errors="replace")
    try:
        p = json.loads(raw)
    except ValueError:
        row, reason = None, "sai định dạng: không phải JSON"
    else:
        row, reason = validate(p, rx)

    if row is None:
        db.execute("INSERT INTO rejected(rx_time, topic, reason, raw) VALUES (?,?,?,?)",
                   (rx, msg.topic, reason, raw))
        db.commit()
        stats["rejected"] += 1
        print("TỪ CHỐI:", reason, "|", raw[:120])
        return

    row["raw"] = raw
    cols = list(row) + ["write_ms"]
    cur = db.execute(
        f"INSERT OR IGNORE INTO telemetry({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [row[c] for c in cols[:-1]] + [None])
    if cur.rowcount == 0:                               # trùng khóa -> giữ bản đầu tiên
        db.execute("INSERT INTO duplicates(rx_time, device_id, boot_id, seq, raw) VALUES (?,?,?,?,?)",
                   (rx, row["device_id"], row["boot_id"], row["seq"], raw))
        db.commit()
        stats["dup"] += 1
        return
    db.commit()
    write_ms = (time.time() - rx) * 1000                # độ trễ ghi (nhận -> commit xong)
    db.execute("UPDATE telemetry SET write_ms=? WHERE id=?", (write_ms, cur.lastrowid))
    db.commit()
    stats[row["quality"]] += 1
    if sum(stats.values()) % 30 == 0:
        print("Thống kê:", stats)


def main():
    global db
    if PASSWORD is None:
        sys.exit("Thiếu biến môi trường MQTT_PASS")
    db = open_db()
    print("DB:", os.path.abspath(DB_PATH))
    cid = "ingest-" + uuid.uuid4().hex[:8]
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid)
    except AttributeError:
        client = mqtt.Client(client_id=cid)
    client.username_pw_set(USER, PASSWORD)
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(1, 5)
    client.connect(BROKER, PORT, keepalive=30)
    try:
        client.loop_forever()      # callback chạy trên chính luồng này -> dùng chung kết nối db an toàn
    except KeyboardInterrupt:
        print("Dừng. Thống kê:", stats)
    finally:
        db.close()


if __name__ == "__main__":
    main()
