"""
Gửi vài bản tin THỬ (do sinh viên tự tạo) để kiểm quy tắc kiểm dữ liệu — mục 4.1 README.
Dùng device_id "test01" và topic riêng để KHÔNG lẫn vào dữ liệu thật của node01.

    py send_test_messages.py      (cần đặt MQTT_HOST, MQTT_USER, MQTT_PASS như khi chạy ingest)
"""
import json
import os
import time

import paho.mqtt.publish as publish

TOPIC = "nhom01/test01/telemetry"
auth = {"username": os.environ.get("MQTT_USER", "nhom01"), "password": os.environ["MQTT_PASS"]}
host = os.environ.get("MQTT_HOST", "localhost")

base = {"device_id": "test01", "ts": 5000, "seq": 1, "temp": 25.0, "hum": 60.0,
        "rain": None, "unit": "C", "valid": True, "state": "DUNG", "boot_id": "thu-nghiem"}

tests = [
    ("1. Sai định dạng (không phải JSON) -> TỪ CHỐI", "abc"),
    ("2. Thiếu trường bắt buộc 'seq' -> TỪ CHỐI",
     json.dumps({k: v for k, v in base.items() if k != "seq"})),
    ("3. 'temp' là chữ, sai kiểu -> TỪ CHỐI", json.dumps({**base, "seq": 2, "temp": "hai muoi"})),
    ("4. Hợp lệ -> ok", json.dumps({**base, "seq": 3})),
    ("5. Cảm biến lỗi, temp/hum = null, valid=false -> NHẬN, missing",
     json.dumps({**base, "seq": 4, "temp": None, "hum": None, "valid": False})),
    ("6. Nhiệt độ 150 °C (ngoài dải) -> NHẬN, suspect", json.dumps({**base, "seq": 5, "temp": 150.0})),
    ("7. Gửi lại đúng bản số 4 (seq=3) -> TRÙNG, bị bỏ qua", json.dumps({**base, "seq": 3})),
]

for name, payload in tests:
    print(name)
    print("   payload:", payload)
    publish.single(TOPIC, payload, qos=1, hostname=host, auth=auth)
    time.sleep(0.5)
print("\nXong. Xem cửa sổ ingest_service để thấy dòng TỪ CHỐI, và chạy:")
print("   py query_timerange.py --device test01 --last-hours 1")
