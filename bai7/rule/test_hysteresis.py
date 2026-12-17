"""
Bài 7 — Thử DAO ĐỘNG QUANH NGƯỠNG bằng dữ liệu GIẢ LẬP (không phải số đo thật).

Chạy CHÍNH rule_engine.Rule (cùng code chạy thật) với đồng hồ giả, một node giả có FSM như Bài 3
(tối đa 20 s, cooldown 5 s, ack ngay), và chuỗi nhiệt độ dao động 31.9 / 32.0 / 32.1 °C quanh ngưỡng 32 °C
(mỗi 2 s một mẫu, 10 phút). So sánh 4 bộ tham số để thấy tham số nào làm hết bật/tắt liên tục.

    py rule\\test_hysteresis.py            -> in kết quả, ghi rule\\test_hysteresis_result.txt
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rule_engine import Rule, RuleConfig      # noqa: E402

DURATION = 600       # giây mô phỏng
PERIOD = 2.0         # chu kỳ telemetry


class FakeNode:
    """FSM tối giản như firmware: DỪNG/CHẠY, tối đa 20 s, cooldown 5 s."""
    def __init__(self):
        self.st, self.since, self.last_end = "DUNG", 0.0, -1e9
        self.starts = 0
        self.toggles = []           # thời điểm đổi trạng thái bơm

    def update(self, now):
        if self.st == "CHAY" and now - self.since >= 20:
            self.st, self.last_end = "DUNG", now
            self.toggles.append(now)

    def cmd(self, c, now):
        self.update(now)
        if c == "ON":
            if self.st == "CHAY":
                return "rejected", "dang CHAY"
            if now - self.last_end < 5:
                return "rejected", "dang cooldown"
            self.st, self.since = "CHAY", now
            self.starts += 1
            self.toggles.append(now)
            return "ok", "da bat bom"
        if self.st == "CHAY":
            self.st, self.last_end = "DUNG", now
            self.toggles.append(now)
        return "ok", "bom dang tat"


def series(seed=7):
    rnd = random.Random(seed)
    return [rnd.choice([31.9, 32.0, 32.1]) for _ in range(int(DURATION / PERIOD) + 1)]


def run(name, cfg, temps, verbose=False):
    clock = [0.0]
    node = FakeNode()
    logs, sent = [], []
    rule = None

    def send(cmd, src):
        cid = f"sim{len(sent):03d}"
        sent.append((clock[0], cmd))
        res, why = node.cmd(cmd, clock[0])
        pend.append((cid, res, why))
        return cid

    pend = []
    rule = Rule(cfg, send, lambda t: logs.append(f"[t={clock[0]:6.1f}s] {t}"), clock=lambda: clock[0])
    readings = []
    t = 0.0
    while t <= DURATION:
        clock[0] = t
        if abs(t / PERIOD - round(t / PERIOD)) < 1e-9:
            readings.insert(0, {"rx": t, "temp": temps[int(round(t / PERIOD))], "quality": "ok"})
            del readings[10:]
        node.update(t)
        rule.step(readings, node.st, "AUTO", 0)
        while pend:
            cid, res, why = pend.pop(0)
            rule.on_result(cid, res, why)
        t = round(t + 1.0, 3)
    ons = sum(1 for _, c in sent if c == "ON")
    gaps = [b - a for a, b in zip(node.toggles, node.toggles[1:])]
    row = (f"{name:<44} | lệnh ON={ons:3d} | lệnh OFF={sum(1 for _, c in sent if c == 'OFF'):3d} | "
           f"bơm bật thật={node.starts:3d} | đổi trạng thái bơm={len(node.toggles):3d} | "
           f"khoảng cách ngắn nhất giữa 2 lần đổi={min(gaps) if gaps else 0:5.1f}s")
    return row, logs


def main():
    temps = series()
    above = sum(1 for x in temps if x > 32.0)
    cases = [
        ("A. Ngây thơ: >32 bật, <32 tắt", RuleConfig(t_on=32.0, hyst=0.0001, n_confirm=1, run_s=1e9, min_gap_s=0, retry_s=0)),
        ("B. + dải trễ 0.5°C", RuleConfig(t_on=32.0, hyst=0.5, n_confirm=1, run_s=1e9, min_gap_s=0, retry_s=0)),
        ("C. + 3 mẫu liên tiếp + chạy tối đa 10 s", RuleConfig(t_on=32.0, hyst=0.5, n_confirm=3, run_s=10, min_gap_s=0, retry_s=15)),
        ("D. + nghỉ tối thiểu 30 s (THAM SỐ CHỌN)", RuleConfig(t_on=32.0, hyst=0.5, n_confirm=3, run_s=10, min_gap_s=30, retry_s=15)),
    ]
    out = ["# Thử dao động quanh ngưỡng — DỮ LIỆU GIẢ LẬP (không phải số đo thật)",
           "# Node giả: FSM Bài 3 (tối đa 20 s, cooldown 5 s), ack ngay. Luật = đúng code rule_engine.py.",
           "# Ngưỡng T_ON = 32.0 °C, mô phỏng 600 s, telemetry 2 s/mẫu, luật chạy mỗi 1 s.", "",
           f"## Kịch bản 1 — DAO ĐỘNG quanh ngưỡng: ngẫu nhiên 31.9/32.0/32.1 °C (seed=7), {above}/{len(temps)} mẫu > 32.0"]
    logs1 = {}
    for name, cfg in cases:
        row, logs = run(name, cfg, temps)
        out.append(row)
        logs1[name[0]] = logs
    hot = [32.6] * len(temps)
    out += ["", "## Kịch bản 2 — NÓNG THẬT kéo dài: 32.6 °C suốt 600 s (luôn trên ngưỡng, không bao giờ mát xuống)"]
    logs2 = {}
    for name, cfg in cases[2:]:
        row, logs = run(name, cfg, hot)
        out.append(row)
        logs2[name[0]] = logs
    out += ["", "# KB1-A (ngây thơ) — 12 dòng log đầu:"] + logs1["A"][:12]
    out += ["", "# KB1-D (tham số chọn) — 14 dòng log đầu:"] + logs1["D"][:14]
    out += ["", "# KB2-C (không nghỉ tối thiểu) — 10 dòng log đầu:"] + logs2["C"][:10]
    out += ["", "# KB2-D (tham số chọn) — 10 dòng log đầu:"] + logs2["D"][:10]
    text = "\n".join(out)
    print(text)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_hysteresis_result.txt"), "w",
              encoding="utf-8") as f:
        f.write(text + "\n")


if __name__ == "__main__":
    main()
