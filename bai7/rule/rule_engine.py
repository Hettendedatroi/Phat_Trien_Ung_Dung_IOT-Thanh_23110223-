"""
Bài 7 — Luật tự động (chạy trên SERVER). File này chỉ chứa LOGIC QUYẾT ĐỊNH, không gọi mạng/DB,
nên test được bằng dữ liệu giả lập (xem test_hysteresis.py). api/server.py nạp dữ liệu thật vào đây.

LUẬT (ngưỡng chỉnh bằng biến môi trường, xem RuleConfig.from_env):
  BẬT bơm khi:  3 mẫu nhiệt độ MỚI NHẤT liên tiếp đều hợp lệ (quality='ok') và > T_ON,
                mẫu mới nhất không cũ quá STALE_S, đang chế độ TỰ ĐỘNG, không bị thủ công ghi đè,
                đã nghỉ đủ MIN_GAP_S kể từ lần chạy trước, không đang chờ ack.
  DỪNG khi (bất kỳ điều kiện nào):
                - đã chạy RUN_S giây (giới hạn của LUẬT; node còn giới hạn riêng 20 s của Bài 3)
                - mẫu mới nhất KHÔNG hợp lệ (null/missing/suspect) hoặc đã cũ quá STALE_S
                - 3 mẫu mới nhất đều < T_OFF = T_ON - HYST   (dải trễ)
                - chuyển sang chế độ THỦ CÔNG (luật tắt bơm mà nó đã bật)
  Không gửi BẬT lặp mỗi vòng để kéo dài: một lần chạy = đúng MỘT lệnh ON.
  Node bị khóa (LỖI, cooldown...) -> node từ chối qua ack -> luật ghi "bị chặn", chờ RETRY_S mới thử lại.
  Luật KHÔNG tự đoán thay node: quyết định an toàn cuối cùng luôn là FSM trên ESP32.
"""
import os
import time
from dataclasses import dataclass


@dataclass
class RuleConfig:
    t_on: float = 30.0        # °C — ngưỡng bật
    hyst: float = 0.5         # °C — dải trễ: chỉ coi là "đã mát" khi < t_on - hyst
    n_confirm: int = 3        # số mẫu liên tiếp phải thỏa (telemetry 2 s/mẫu -> ~6 s)
    run_s: float = 10.0       # giây — thời gian chạy tối đa của MỘT lần luật bật bơm
    stale_s: float = 10.0     # giây — mẫu mới nhất cũ hơn -> coi là mất dữ liệu
    min_gap_s: float = 30.0   # giây — thời gian giữ TẮT tối thiểu giữa 2 lần luật bật
    retry_s: float = 15.0     # giây — chờ sau khi node từ chối / không ack rồi mới thử lại

    @property
    def t_off(self):
        return self.t_on - self.hyst

    @classmethod
    def from_env(cls):
        e = os.environ.get
        return cls(t_on=float(e("RULE_T_ON", 30.0)), hyst=float(e("RULE_HYST", 0.5)),
                   n_confirm=int(e("RULE_N", 3)), run_s=float(e("RULE_RUN_S", 10)),
                   stale_s=float(e("RULE_STALE_S", 10)), min_gap_s=float(e("RULE_MIN_GAP_S", 30)),
                   retry_s=float(e("RULE_RETRY_S", 15)))

    def describe(self):
        return (f"BẬT khi {self.n_confirm} mẫu liên tiếp > {self.t_on:.1f}°C; "
                f"DỪNG khi {self.n_confirm} mẫu < {self.t_off:.1f}°C (trễ {self.hyst}°C) "
                f"hoặc chạy {self.run_s:g}s hoặc dữ liệu null/cũ > {self.stale_s:g}s; "
                f"nghỉ tối thiểu {self.min_gap_s:g}s giữa 2 lần")


STATE_VN = {"IDLE": "Đang theo dõi", "WAIT_ON": "Đã gửi BẬT, chờ ack", "RUNNING": "Luật đang chạy bơm",
            "WAIT_OFF": "Đã gửi TẮT, chờ ack", "REST": "Nghỉ tối thiểu", "BLOCKED": "Bị node chặn, chờ thử lại"}


class Rule:
    def __init__(self, cfg, send_fn, log_fn, clock=time.time):
        """send_fn(cmd, reason) -> cmd_id | None ;  log_fn(text)"""
        self.cfg, self.send, self.log, self.clock = cfg, send_fn, log_fn, clock
        self.state = "IDLE"
        self.pending = None          # (cmd_id, "ON"/"OFF")
        self.run_start = 0.0
        self.last_stop = -1e9
        self.blocked_until = 0.0
        self.last_reason = None      # chống lặp log "không hành động"
        self.last_info = ""
        self.activations = 0

    # ------------------------------------------------------------------ dữ liệu
    def _check(self, now, readings):
        """readings: mới nhất trước, mỗi phần tử {'rx','temp','quality'}"""
        if not readings:
            return dict(fresh=False, valid=False, why="chưa có dữ liệu", temp=None, age=None, high=False, low=False)
        r0 = readings[0]
        age = now - r0["rx"]
        fresh = age <= self.cfg.stale_s
        valid = r0["quality"] == "ok" and r0["temp"] is not None
        last = readings[:self.cfg.n_confirm]
        enough = len(last) == self.cfg.n_confirm and all(r["quality"] == "ok" and r["temp"] is not None for r in last)
        high = enough and all(r["temp"] > self.cfg.t_on for r in last)
        low = enough and all(r["temp"] < self.cfg.t_off for r in last)
        if not fresh:
            why = f"dữ liệu cũ {age:.0f}s > {self.cfg.stale_s:g}s"
        elif not valid:
            why = f"mẫu mới nhất không hợp lệ (quality={r0['quality']}, temp=null)"
        else:
            why = ""
        return dict(fresh=fresh, valid=valid, why=why, temp=r0["temp"], age=age, high=high, low=low,
                    temps=[r["temp"] for r in last])

    def _fmt(self, d, node_st):
        t = "null" if d["temp"] is None else f"{d['temp']:.1f}°C"
        age = "?" if d["age"] is None else f"{d['age']:.1f}s"
        return f"temp={t} (3 mẫu: {d.get('temps')}), valid={str(d['valid']).lower()}, tuổi dữ liệu={age}, node={node_st or '?'}"

    def _quiet(self, key, text):
        """Log 'không hành động' chỉ khi lý do đổi (không spam mỗi giây)."""
        if key != self.last_reason:
            self.last_reason = key
            self.log("KHÔNG CHẠY  | " + text)

    # ------------------------------------------------------------------ vòng quyết định (gọi mỗi ~1 s)
    def step(self, readings, node_st, mode, override_left):
        """mode: 'AUTO'/'MANUAL'; override_left: giây còn lại của thủ công ghi đè (0 = không)."""
        now = self.clock()
        c = self.cfg
        d = self._check(now, readings)
        info = self._fmt(d, node_st)
        self.last_info = info

        if self.state in ("WAIT_ON", "WAIT_OFF"):
            return                                            # chờ ack/timeout từ server

        # ---- không ở chế độ tự động hiệu lực
        if mode != "AUTO" or override_left > 0:
            if self.state == "RUNNING":
                if mode != "AUTO":
                    self._send_off(f"chuyển sang THỦ CÔNG -> luật tắt bơm mà nó đã bật | {info}")
                else:
                    self.log(f"BÀN GIAO   | thủ công ghi đè trong lúc luật đang chạy -> luật dừng quản lý, "
                             f"không gửi lệnh | {info}")
                    self._to_rest(now)
            why = "chế độ THỦ CÔNG" if mode != "AUTO" else f"thủ công đang ghi đè (còn {override_left:.0f}s)"
            self._quiet("paused:" + why.split(" (")[0], f"{why} -> luật tạm dừng")
            return

        # ---- đang chạy: kiểm điều kiện dừng
        if self.state == "RUNNING":
            ran = now - self.run_start
            if node_st and node_st != "CHAY" and ran > 2:
                self.log(f"NODE DỪNG  | FSM node đã ở {node_st} sau {ran:.1f}s (node tự dừng/khóa) -> luật kết thúc "
                         f"lần chạy, không gửi lệnh | {info}")
                self._to_rest(now)
            elif not d["fresh"] or not d["valid"]:
                self._send_off(f"{d['why']} -> DỪNG AN TOÀN | {info}")
            elif ran >= c.run_s:
                self._send_off(f"đã chạy {ran:.1f}s >= {c.run_s:g}s (giới hạn luật) | {info}")
            elif d["low"]:
                self._send_off(f"{c.n_confirm} mẫu < T_OFF={c.t_off:.1f}°C (đã mát) | {info}")
            return

        # ---- IDLE / REST / BLOCKED: có được bật không?
        if self.state == "REST":
            left = c.min_gap_s - (now - self.last_stop)
            if left > 0:
                self._quiet("rest", f"đang nghỉ tối thiểu {c.min_gap_s:g}s (còn {left:.0f}s) | {info}")
                return
            self.state = "IDLE"
        if self.state == "BLOCKED":
            if now < self.blocked_until:
                return
            self.state = "IDLE"

        if not d["fresh"] or not d["valid"]:
            self._quiet("invalid:" + d["why"][:12], f"{d['why']} -> không bật | {info}")
            return
        if not d["high"]:
            self._quiet("below", f"chưa đủ {c.n_confirm} mẫu liên tiếp > {c.t_on:.1f}°C | {info}")
            return
        if node_st == "CHAY":
            self._quiet("node_run", f"node đang CHẠY do nguồn khác -> luật không gửi thêm | {info}")
            return
        # ĐỦ ĐIỀU KIỆN
        cmd_id = self.send("ON", "auto")
        self.last_reason = None
        if cmd_id is None:
            self.log(f"LỖI GỬI    | không gửi được (API mất broker) | {info}")
            self._block(now)
            return
        self.pending = (cmd_id, "ON")
        self.state = "WAIT_ON"
        self.activations += 1
        self.log(f"KÍCH HOẠT  | temp {d['temps']} > {c.t_on:.1f}°C ({c.n_confirm} mẫu), valid=true, "
                 f"dữ liệu {d['age']:.1f}s, node={node_st or '?'} -> gửi lệnh BẬT bơm, cmd_id={cmd_id}")

    # ------------------------------------------------------------------ kết quả lệnh (server gọi)
    def on_result(self, cmd_id, outcome, reason=""):
        """outcome: 'ok' | 'rejected' | 'timeout'"""
        if not self.pending or self.pending[0] != cmd_id:
            return False
        now = self.clock()
        cmd = self.pending[1]
        self.pending = None
        if cmd == "ON":
            if outcome == "ok":
                self.state, self.run_start = "RUNNING", now
                self.log(f"ACK OK     | cmd_id={cmd_id} BẬT đã được node xác nhận -> luật đang chạy (tối đa {self.cfg.run_s:g}s)")
            else:
                why = f"node từ chối: {reason}" if outcome == "rejected" else "không có ack (quá hạn)"
                self.log(f"BỊ CHẶN    | cmd_id={cmd_id} {why} -> luật KHÔNG vượt qua, thử lại sau {self.cfg.retry_s:g}s")
                self._block(now)
        else:
            if outcome == "ok":
                self.log(f"ACK OK     | cmd_id={cmd_id} TẮT đã được node xác nhận")
            else:
                self.log(f"CẢNH BÁO   | cmd_id={cmd_id} TẮT {outcome} ({reason}) — node vẫn tự dừng theo giới hạn 20s/FSM")
            self._to_rest(now)
        return True

    # ------------------------------------------------------------------ nội bộ
    def _send_off(self, why):
        cmd_id = self.send("OFF", "auto")
        self.log(f"DỪNG       | {why} -> gửi lệnh TẮT bơm, cmd_id={cmd_id}")
        if cmd_id is None:
            self._to_rest(self.clock())
        else:
            self.pending = (cmd_id, "OFF")
            self.state = "WAIT_OFF"

    def _to_rest(self, now):
        self.state, self.last_stop, self.last_reason = "REST", now, None

    def _block(self, now):
        self.state, self.blocked_until, self.last_reason = "BLOCKED", now + self.cfg.retry_s, None

    def status(self):
        now = self.clock()
        s = {"state": self.state, "state_vn": STATE_VN[self.state], "activations": self.activations,
             "config": self.cfg.describe(), "t_on": self.cfg.t_on, "t_off": self.cfg.t_off,
             "info": self.last_info}
        if self.state == "RUNNING":
            s["run_left"] = max(0.0, self.cfg.run_s - (now - self.run_start))
        if self.state == "REST":
            s["rest_left"] = max(0.0, self.cfg.min_gap_s - (now - self.last_stop))
        if self.state == "BLOCKED":
            s["retry_left"] = max(0.0, self.blocked_until - now)
        return s
