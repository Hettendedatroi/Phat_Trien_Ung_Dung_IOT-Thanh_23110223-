"""
Bài 7 — API Bài 6 + LUẬT TỰ ĐỘNG (rule/rule_engine.py) + chế độ TỰ ĐỘNG / THỦ CÔNG.

  - Luật chạy trong tiến trình này mỗi 1 s, đọc 5 mẫu mới nhất từ DB Bài 5 + trạng thái FSM node (topic state).
  - Lệnh của luật đi CÙNG đường với lệnh thủ công: cmd_id -> broker -> FSM node -> ack (người gửi = luat_tu_dong).
  - Quy tắc ưu tiên nguồn lệnh:
      1. FSM trên node (Bài 3) luôn có quyền cuối: LỖI/cooldown/cảm biến lỗi -> node từ chối, luật KHÔNG vượt qua.
      2. Chế độ THỦ CÔNG: luật không gửi lệnh nào (chỉ ghi log).
      3. Chế độ TỰ ĐỘNG + người vận hành gửi ON/OFF/PWM -> THỦ CÔNG GHI ĐÈ trong OVERRIDE_S giây (mặc định 60),
         luật tạm dừng, hết hạn thì quay lại tự động và phải thấy dữ liệu MỚI đủ điều kiện mới bật lại.
      4. Lệnh OFF luôn được chấp nhận (từ bất kỳ người vận hành nào, ở mọi chế độ).
      5. Đổi chế độ KHÔNG gửi gì xuống node -> không thể dùng để bỏ khóa LỖI.
  - Khởi động ở chế độ THỦ CÔNG (an toàn); bật TỰ ĐỘNG bằng nút trên giao diện hoặc POST /api/mode.
  - decision_log.txt: mọi quyết định của luật + mọi lần đổi chế độ / ghi đè.

---------------- (mô tả gốc Bài 6) ----------------
Bài 6 — API + dashboard giám sát/điều khiển có xác nhận (ack).

  - Đọc số đo mới nhất từ DB của Bài 5 (bai5/data/greenhouse.db) -> /api/latest
  - POST /api/cmd: KIỂM QUYỀN (token) -> tạo cmd_id -> publish nhom01/node01/cmd (QoS1, KHÔNG retained)
  - Nghe nhom01/node01/ack: chỉ "đã xác nhận" khi ack đúng node + đúng cmd_id + result=ok
  - Quá ACK_TIMEOUT giây không có ack -> "quá hạn" (không coi là thành công hay thất bại)
  - Ack đến sau khi đã quá hạn -> "xác nhận muộn" / "từ chối muộn" (KHÔNG tự gửi lại lệnh)
  - Mọi bước ghi vào cmd_ack_log.txt; log của node (topic .../log) ghi vào node_log.txt

Chạy (PowerShell, đứng trong thư mục bai6):
    py -m pip install paho-mqtt
    $env:MQTT_HOST="localhost"; $env:MQTT_USER="nhom01"; $env:MQTT_PASS="..."
    $env:OPERATOR_TOKEN="tu-dat-1-chuoi-dai"; $env:VIEWER_TOKEN="tu-dat-chuoi-khac"
    py api\\server.py
Mở http://localhost:8090
"""
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import paho.mqtt.client as mqtt

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "rule"))
from rule_engine import Rule, RuleConfig   # noqa: E402  (BAI7)
from collections import deque              # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

BROKER = os.environ.get("MQTT_HOST", "localhost")
PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("MQTT_USER", "nhom01")
MQTT_PASS = os.environ.get("MQTT_PASS")
DEVICE = os.environ.get("DEVICE_ID", "node01")
BASE = f"nhom01/{DEVICE}"
HTTP_HOST = os.environ.get("API_HOST", "127.0.0.1")
HTTP_PORT = int(os.environ.get("API_PORT", "8090"))

TELEMETRY_DB = os.environ.get("TELEMETRY_DB", os.path.join(ROOT, "..", "bai5", "data", "greenhouse.db"))
CMD_DB = os.path.join(ROOT, "data", "commands.db")
CMD_LOG = os.path.join(ROOT, "cmd_ack_log.txt")
NODE_LOG = os.path.join(ROOT, "node_log.txt")
DECISION_LOG = os.path.join(ROOT, "decision_log.txt")          # BAI7
OVERRIDE_S = float(os.environ.get("OVERRIDE_S", "60"))         # BAI7: thủ công ghi đè bao lâu

ACK_TIMEOUT_S = float(os.environ.get("ACK_TIMEOUT", "5"))      # chờ ack
CMD_VALID_S = int(os.environ.get("CMD_VALID", "10"))           # hiệu lực lệnh ở node (độc lập timeout)
STALE_S = 30                                                    # dữ liệu cũ hơn -> "dữ liệu đã cũ"

# Tài khoản: token -> (tên, vai trò). Chỉ vai "operator" được gửi lệnh.
TOKENS = {}
if os.environ.get("OPERATOR_TOKEN"):
    TOKENS[os.environ["OPERATOR_TOKEN"]] = ("van_hanh", "operator")
if os.environ.get("VIEWER_TOKEN"):
    TOKENS[os.environ["VIEWER_TOKEN"]] = ("chi_xem", "viewer")

ALLOWED = ("ON", "OFF", "STATUS")          # + "PWM n" (1..100), "FAULTTEST n" (1..30, BAI7: giả lập LỖI)

if MQTT_PASS is None or not TOKENS:
    sys.exit("Thiếu MQTT_PASS hoặc OPERATOR_TOKEN/VIEWER_TOKEN (xem hướng dẫn đầu file).")

# ---------------------------------------------------------------- log + DB lệnh
lock = threading.Lock()
os.makedirs(os.path.dirname(CMD_DB), exist_ok=True)
cdb = sqlite3.connect(CMD_DB, check_same_thread=False)
cdb.execute("""CREATE TABLE IF NOT EXISTS commands(
    cmd_id TEXT PRIMARY KEY, user TEXT, cmd TEXT, sent_at REAL, exp INTEGER,
    status TEXT, ack_at REAL, ack_result TEXT, ack_reason TEXT, ack_state TEXT)""")
cdb.commit()


def now_str(t=None):
    t = time.time() if t is None else t
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S.") + f"{int(t * 1000) % 1000:03d}"


def log(event, cmd_id="-", **kv):
    line = f"{now_str()} | {event:<14} | cmd_id={cmd_id} | " + " ".join(f"{k}={v}" for k, v in kv.items())
    print(line)
    with open(CMD_LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ---------------------------------------------------------------- MQTT
# --- trạng thái sống của node (cho khung máy trạng thái trên giao diện) ---
live = {"state": None, "state_rx": 0.0, "node_status": None}
live_logs = []              # [(id, "HH:MM:SS.mmm", dòng log)]
live_log_id = 0
transitions = []            # lịch sử chuyển trạng thái FSM do node báo
ST_NAME = {"DUNG": "Dừng", "CHAY": "Chạy", "LOI": "Lỗi"}


def on_connect(client, userdata, flags, rc, *args):
    if getattr(rc, "value", rc) == 0:
        client.subscribe(BASE + "/ack", 1)
        client.subscribe(BASE + "/log", 0)
        client.subscribe(BASE + "/state", 0)
        client.subscribe(BASE + "/status", 1)
        log("MQTT_CONNECTED", broker=f"{BROKER}:{PORT}")


def on_live(topic, text):
    """state / status / log -> bộ nhớ cho /api/live. Trả True nếu đã xử lý."""
    global live_log_id
    if topic.endswith("/state"):
        try:
            s = json.loads(text)
        except ValueError:
            return True
        with lock:
            live["state"], live["state_rx"] = s, time.time()
        return True
    if topic.endswith("/status"):
        with lock:
            live["node_status"] = text
        return True
    if topic.endswith("/log"):
        ts = now_str()
        with open(NODE_LOG, "a", encoding="utf-8") as f:
            f.write(f"{ts} | {text}\n")
        with lock:
            live_log_id += 1
            live_logs.append((live_log_id, ts[11:], text))
            del live_logs[:-500]
            # dòng chuyển trạng thái của firmware: "[12345] -> DUNG (lenh OFF)"
            if "] -> " in text:
                rest = text.split("] -> ", 1)[1]
                to = rest.split(" ", 1)[0]
                reason = rest[len(to):].strip().strip("()")
                if transitions:
                    frm = transitions[-1]["to"]
                elif live["state"]:          # dòng log đến trước bản tin state mới -> state vẫn là trạng thái cũ
                    frm = ("DUNG", "CHAY", "LOI")[live["state"].get("st", 0)]
                else:
                    frm = None
                transitions.append({"t": ts[11:19], "from": frm, "to": to,
                                    "from_vn": ST_NAME.get(frm, "?"), "to_vn": ST_NAME.get(to, to),
                                    "reason": reason})
                del transitions[:-30]
        return True
    return False


def on_message(client, userdata, msg):
    text = msg.payload.decode("utf-8", errors="replace")
    if on_live(msg.topic, text):
        return
    rx = time.time()
    try:
        a = json.loads(text)
        cmd_id, dev, result = a["cmd_id"], a["device_id"], a["result"]
    except (ValueError, KeyError, TypeError):
        log("ACK_BAD_FORMAT", raw=text[:120])
        return
    if dev != DEVICE:
        log("ACK_WRONG_NODE", cmd_id, device=dev)
        return
    with lock:
        row = cdb.execute("SELECT status, sent_at FROM commands WHERE cmd_id=?", (cmd_id,)).fetchone()
        if row is None:
            log("ACK_UNKNOWN_ID", cmd_id, result=result)        # ack không khớp lệnh nào của API
            return
        status, sent_at = row
        ok = (result == "ok")
        if status == "pending":
            new = "confirmed" if ok else "rejected_node"
        elif status == "timeout":
            new = "confirmed_late" if ok else "rejected_late"   # ghi nhận muộn, KHÔNG gửi lại lệnh
        else:
            log("ACK_REPEAT", cmd_id, result=result, duplicate=a.get("duplicate"), current=status)
            return
        cdb.execute("UPDATE commands SET status=?, ack_at=?, ack_result=?, ack_reason=?, ack_state=? WHERE cmd_id=?",
                    (new, rx, result, a.get("reason", ""), a.get("state", ""), cmd_id))
        cdb.commit()
    log("ACK_" + new.upper(), cmd_id, result=result, reason=f"\"{a.get('reason', '')}\"",
        node_state=a.get("state"), duplicate=a.get("duplicate"), rtt_ms=int((rx - sent_at) * 1000))
    rule_notify(cmd_id, new, a.get("reason", ""))                 # BAI7


cid = "api-" + uuid.uuid4().hex[:8]
try:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid)
except AttributeError:
    client = mqtt.Client(client_id=cid)
client.username_pw_set(MQTT_USER, MQTT_PASS)
client.on_connect = on_connect
client.on_message = on_message
client.reconnect_delay_set(1, 5)
client.connect_async(BROKER, PORT, keepalive=15)
client.loop_start()


def timeout_watcher():
    while True:
        time.sleep(0.2)
        limit = time.time() - ACK_TIMEOUT_S
        with lock:
            rows = cdb.execute("SELECT cmd_id, cmd, sent_at FROM commands WHERE status='pending' AND sent_at < ?",
                               (limit,)).fetchall()
            for cmd_id, cmd, sent_at in rows:
                cdb.execute("UPDATE commands SET status='timeout' WHERE cmd_id=?", (cmd_id,))
            cdb.commit()
        for cmd_id, cmd, sent_at in rows:
            log("TIMEOUT", cmd_id, cmd=cmd, waited_s=ACK_TIMEOUT_S,
                note="chua co ack - KHONG ket luan thanh cong hay that bai")
            rule_notify(cmd_id, "timeout", "")                        # BAI7


threading.Thread(target=timeout_watcher, daemon=True).start()


# ---------------------------------------------------------------- gửi lệnh (dùng chung: thủ công + luật)
def send_command(cmd, user):
    """Tạo cmd_id, lưu 'pending', publish QoS1 không retained. Trả cmd_id, hoặc None nếu mất broker."""
    if not client.is_connected():
        log("BROKER_DOWN", cmd=cmd, user=user, published="NO")
        return None
    cmd_id = uuid.uuid4().hex[:12]
    sent = time.time()
    exp = int(sent) + CMD_VALID_S
    payload = json.dumps({"cmd_id": cmd_id, "cmd": cmd, "exp": exp})
    with lock:
        cdb.execute("INSERT INTO commands(cmd_id, user, cmd, sent_at, exp, status) VALUES (?,?,?,?,?, 'pending')",
                    (cmd_id, user, cmd, sent, exp))
        cdb.commit()
    info = client.publish(BASE + "/cmd", payload, qos=1, retain=False)
    log("PUBLISHED", cmd_id, cmd=cmd, user=user, topic=BASE + "/cmd", qos=1, retain=False, exp=exp, mid=info.mid)
    return cmd_id


# ---------------------------------------------------------------- BAI7: chế độ + luật tự động
recent_decisions = deque(maxlen=40)
mode_state = {"mode": "MANUAL", "override_until": 0.0, "override_by": None}
rule_lock = threading.Lock()
rule_cmd_ids = set()


def dlog(text):
    line = f"[{now_str()[11:19]}] {text}"
    print("RULE |", line)
    recent_decisions.append(line)
    with open(DECISION_LOG, "a", encoding="utf-8") as f:
        f.write(now_str()[:10] + " " + line + "\n")


def rule_send(cmd, src):
    cid = send_command(cmd, "luat_tu_dong")
    if cid:
        rule_cmd_ids.add(cid)
    return cid


rule = Rule(RuleConfig.from_env(), rule_send, dlog)


def rule_notify(cmd_id, status, reason):
    if cmd_id not in rule_cmd_ids:
        return
    outcome = {"confirmed": "ok", "rejected_node": "rejected", "timeout": "timeout"}.get(status)
    if outcome:
        with rule_lock:
            rule.on_result(cmd_id, outcome, reason)
    elif status in ("confirmed_late", "rejected_late"):
        dlog(f"ACK MUỘN   | cmd_id={cmd_id} {status} ({reason}) — luật đã coi là quá hạn; node tự giới hạn 20s/FSM")


def override_left():
    return max(0.0, mode_state["override_until"] - time.time())


def node_state_now():
    with lock:
        st, rx = live["state"], live["state_rx"]
    if not st or time.time() - rx > 3:
        return None                      # không biết trạng thái node (cũ > 3 s)
    return ("DUNG", "CHAY", "LOI")[st.get("st", 0)]


def read_recent(n=5):
    if not os.path.exists(TELEMETRY_DB):
        return []
    db = sqlite3.connect(f"file:{TELEMETRY_DB}?mode=ro", uri=True, timeout=2)
    try:
        rows = db.execute("""SELECT rx_time, temp, quality FROM telemetry WHERE device_id=?
                             ORDER BY rx_time DESC LIMIT ?""", (DEVICE, n)).fetchall()
    finally:
        db.close()
    return [{"rx": r[0], "temp": r[1], "quality": r[2]} for r in rows]


def rule_loop():
    was_override = False
    while True:
        time.sleep(1.0)
        try:
            ol = override_left()
            if was_override and ol <= 0 and mode_state["mode"] == "AUTO":
                dlog("CHẾ ĐỘ     | hết thủ công ghi đè -> quay lại TỰ ĐỘNG; luật phải thấy dữ liệu MỚI đủ điều kiện mới bật")
                log("MODE", what="override_end")
            was_override = ol > 0
            readings = read_recent()
            with rule_lock:
                rule.step(readings, node_state_now(), mode_state["mode"], ol)
        except Exception as e:          # không để luật chết im lặng
            dlog(f"LỖI LUẬT   | {e!r}")


threading.Thread(target=rule_loop, daemon=True).start()


# ---------------------------------------------------------------- dữ liệu Bài 5
def latest_telemetry():
    if not os.path.exists(TELEMETRY_DB):
        return {"has_data": False, "error": "không tìm thấy DB Bài 5: " + TELEMETRY_DB}
    db = sqlite3.connect(f"file:{TELEMETRY_DB}?mode=ro", uri=True, timeout=2)
    try:
        r = db.execute("""SELECT rx_time, temp, hum, unit, quality FROM telemetry
                          WHERE device_id=? ORDER BY rx_time DESC LIMIT 1""", (DEVICE,)).fetchone()
        last_ok = db.execute("""SELECT rx_time, temp, hum FROM telemetry
                          WHERE device_id=? AND quality='ok' ORDER BY rx_time DESC LIMIT 1""", (DEVICE,)).fetchone()
    finally:
        db.close()
    if r is None:
        return {"has_data": False}
    age = time.time() - r[0]
    return {"has_data": True, "rx_time": r[0], "rx_str": now_str(r[0])[:19], "age_s": round(age, 1),
            "stale": age > STALE_S, "temp": r[1], "hum": r[2], "unit": r[3], "quality": r[4],
            "last_ok": None if last_ok is None else
            {"rx_str": now_str(last_ok[0])[:19], "temp": last_ok[1], "hum": last_ok[2]}}


# ---------------------------------------------------------------- HTTP
def auth(headers):
    h = headers.get("Authorization", "")
    tok = h[7:] if h.startswith("Bearer ") else ""
    return TOKENS.get(tok)          # None = token sai / thiếu


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj, ctype="application/json"):
        raw = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            with open(os.path.join(ROOT, "dashboard", "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html")
        who = auth(self.headers)
        if who is None:
            return self._send(401, {"error": "token không hợp lệ"})
        if path == "/api/latest":
            return self._send(200, {**latest_telemetry(), "server_time": now_str()[:19],
                                    "mqtt_ok": client.is_connected(), "user": who[0], "role": who[1]})
        if path == "/api/live":
            since = 0
            q = self.path.partition("?")[2]
            for kv in q.split("&"):
                if kv.startswith("since=") and kv[6:].isdigit():
                    since = int(kv[6:])
            with lock:
                st, rx = live["state"], live["state_rx"]
                out = {"state": st,
                       "state_age_ms": int((time.time() - rx) * 1000) if rx else None,
                       "node_status": live["node_status"],
                       "mqtt_ok": client.is_connected(),
                       "logs": [l for l in live_logs if l[0] > since][-200:],
                       "last_id": live_log_id,
                       "transitions": transitions[-12:][::-1]}
            return self._send(200, out)
        if path == "/api/rule":                                   # BAI7
            with rule_lock:
                st = rule.status()
            return self._send(200, {"mode": mode_state["mode"], "override_left": round(override_left(), 1),
                                    "override_by": mode_state["override_by"], "override_s": OVERRIDE_S,
                                    "rule": st, "decisions": list(recent_decisions)[-15:][::-1]})
        if path == "/api/commands":
            with lock:
                rows = cdb.execute("""SELECT cmd_id, user, cmd, sent_at, status, ack_at, ack_result, ack_reason, ack_state
                                      FROM commands ORDER BY sent_at DESC LIMIT 15""").fetchall()
            keys = ("cmd_id", "user", "cmd", "sent_at", "status", "ack_at", "ack_result", "ack_reason", "ack_state")
            out = [dict(zip(keys, r)) for r in rows]
            for c in out:
                c["sent_str"] = now_str(c["sent_at"])
                c["ack_str"] = now_str(c["ack_at"]) if c["ack_at"] else None
                c["wait_left"] = max(0, round(c["sent_at"] + ACK_TIMEOUT_S - time.time(), 1))
            return self._send(200, {"commands": out, "ack_timeout": ACK_TIMEOUT_S})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/api/mode":                              # BAI7
            return self.post_mode()
        if self.path != "/api/cmd":
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length", "0") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            cmd = str(body.get("cmd", "")).strip().upper()[:24]
        except ValueError:
            cmd = ""
        client_ip = self.client_address[0]

        # 1) KIỂM QUYỀN — trước mọi việc khác, lệnh bị chặn KHÔNG đi tới broker
        who = auth(self.headers)
        if who is None:
            log("DENIED_401", cmd=cmd, ip=client_ip, reason="\"token sai/thieu\"", published="NO")
            return self._send(401, {"status": "denied", "error": "token không hợp lệ — lệnh KHÔNG được gửi"})
        user, role = who
        if role != "operator":
            log("DENIED_403", cmd=cmd, user=user, role=role, ip=client_ip,
                reason="\"vai tro khong duoc dieu khien\"", published="NO")
            return self._send(403, {"status": "denied", "error": f"tài khoản '{user}' ({role}) không có quyền điều khiển"})

        # 2) kiểm lệnh hợp lệ
        valid = (cmd in ALLOWED
                 or (cmd.startswith("PWM ") and cmd[4:].isdigit() and 1 <= int(cmd[4:]) <= 100)
                 or (cmd.startswith("FAULTTEST ") and cmd[10:].isdigit() and 1 <= int(cmd[10:]) <= 30))
        if not valid:
            log("BAD_COMMAND", cmd=cmd, user=user)
            return self._send(400, {"status": "invalid", "error": "lệnh không hợp lệ"})
        # BAI7: lệnh điều khiển thủ công trong chế độ TỰ ĐỘNG -> thủ công ghi đè OVERRIDE_S giây
        controls = cmd in ("ON", "OFF") or cmd.startswith("PWM ")
        if controls and mode_state["mode"] == "AUTO":
            mode_state["override_until"] = time.time() + OVERRIDE_S
            mode_state["override_by"] = user
            dlog(f"GHI ĐÈ     | {user} gửi {cmd} trong chế độ TỰ ĐỘNG -> luật tạm dừng {OVERRIDE_S:g}s, "
                 f"lệnh thủ công được thực hiện (qua FSM node như mọi lệnh)")
            log("MODE", what="manual_override", user=user, cmd=cmd, seconds=OVERRIDE_S)

        # 3) tạo cmd_id, lưu, publish (QoS1, retain=False)
        cmd_id = send_command(cmd, user)
        if cmd_id is None:
            return self._send(503, {"status": "not_sent", "error": "API chưa kết nối broker"})
        # 202 = API ĐÃ NHẬN yêu cầu, KHÔNG có nghĩa là node đã thực hiện
        self._send(202, {"status": "pending", "cmd_id": cmd_id,
                         "note": "đã gửi tới broker, đang chờ ack từ node"})

    def post_mode(self):                                          # BAI7
        n = int(self.headers.get("Content-Length", "0") or 0)
        try:
            want = str(json.loads(self.rfile.read(n) or b"{}").get("mode", "")).upper()
        except ValueError:
            want = ""
        who = auth(self.headers)
        if who is None or who[1] != "operator":
            log("DENIED_MODE", user=(who or ("?",))[0], want=want, published="NO")
            return self._send(403 if who else 401, {"error": "không có quyền đổi chế độ"})
        if want not in ("AUTO", "MANUAL"):
            return self._send(400, {"error": "mode phải là AUTO hoặc MANUAL"})
        old = mode_state["mode"]
        mode_state["mode"] = want
        mode_state["override_until"], mode_state["override_by"] = 0.0, None
        node = node_state_now()
        if want == "AUTO":
            note = ("luật bắt đầu theo dõi; chỉ bật khi thấy dữ liệu MỚI đủ điều kiện. "
                    "Đổi chế độ KHÔNG gửi gì xuống node -> khóa LỖI (nếu có) vẫn giữ")
        else:
            note = "luật ngừng gửi lệnh; nếu luật đang chạy bơm, luật gửi TẮT ở vòng kế tiếp"
        dlog(f"CHẾ ĐỘ     | {who[0]} đổi {old} -> {want} (node={node or '?'}) — {note}")
        log("MODE", what="switch", user=who[0], old=old, new=want, node_state=node)
        self._send(200, {"mode": want})

if __name__ == "__main__":
    log("API_START", http=f"http://{HTTP_HOST}:{HTTP_PORT}", ack_timeout_s=ACK_TIMEOUT_S,
        cmd_valid_s=CMD_VALID_S, telemetry_db=os.path.abspath(TELEMETRY_DB))
    dlog(f"KHỞI ĐỘNG  | chế độ THỦ CÔNG; luật: {rule.cfg.describe()}; thủ công ghi đè {OVERRIDE_S:g}s")
    ThreadingHTTPServer((HTTP_HOST, HTTP_PORT), Handler).serve_forever()
