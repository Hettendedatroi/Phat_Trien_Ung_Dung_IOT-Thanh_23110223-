"""
Bài 5 — Truy vấn theo thiết bị + khoảng thời gian, vẽ biểu đồ, xuất log đối chiếu restart.

Ví dụ:
  # 1 giờ gần nhất (truy vấn mẫu)
  python query_timerange.py --device node01 --last-hours 1 --plot chart.png
  # Khoảng CỐ ĐỊNH T0/T1 (giờ địa phương) — dùng cho đối chiếu trước/sau restart
  python query_timerange.py --device node01 --t0 "2026-12-18 09:00:00" --t1 "2026-12-18 09:30:00" > log_before_restart.txt
"""
import argparse
import hashlib
import os
import sqlite3
import time
from datetime import datetime

DB_PATH = os.environ.get("DB_PATH", os.path.join("data", "greenhouse.db"))

SQL = """
SELECT device_id, boot_id, seq, rx_time, temp, hum, quality, note
FROM telemetry
WHERE device_id = ? AND rx_time >= ? AND rx_time < ?
ORDER BY rx_time, boot_id, seq
"""


def parse_local(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp()


def fmt(t):
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def query(device, t0, t1):
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)   # kết nối ĐỌC riêng, chỉ đọc
    rows = db.execute(SQL, (device, t0, t1)).fetchall()
    db.close()
    return rows


def plot(rows, out, period_s=2.0):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    import numpy as np

    t = np.array([datetime.fromtimestamp(r[3]) for r in rows])
    temp = np.array([np.nan if r[4] is None else r[4] for r in rows], dtype=float)
    hum = np.array([np.nan if r[5] is None else r[5] for r in rows], dtype=float)
    q = np.array([r[6] for r in rows])
    rx = np.array([r[3] for r in rows])

    # Ngắt đường khi khoảng cách giữa 2 mẫu > 3 chu kỳ (mất bản tin) -> không nối liền qua chỗ trống
    gap = np.r_[False, np.diff(rx) > 3 * period_s]
    temp_line, hum_line = temp.copy(), hum.copy()
    temp_line[gap] = np.nan
    hum_line[gap] = np.nan
    temp_line[q == "suspect"] = np.nan
    hum_line[q == "suspect"] = np.nan

    fig, ax1 = plt.subplots(figsize=(11, 5))
    ax2 = ax1.twinx()
    ax1.plot(t, temp_line, color="tab:red", lw=1.2, label="Nhiệt độ (°C)")
    ax2.plot(t, hum_line, color="tab:blue", lw=1.2, label="Độ ẩm (%RH)")

    sus = q == "suspect"
    if sus.any():
        ax1.scatter(t[sus], temp[sus], marker="x", color="black", zorder=5, label="Nghi ngờ (ngoài dải)")
    miss = q == "missing"
    if miss.any():   # KHÔNG vẽ thành 0: đánh dấu vạch dọc ở vị trí thiếu
        for x in t[miss]:
            ax1.axvline(x, color="orange", alpha=0.35, lw=1)
        ax1.plot([], [], color="orange", alpha=0.6, label=f"Thiếu giá trị (valid=false): {miss.sum()}")

    ax1.set_ylabel("Nhiệt độ (°C)")
    ax2.set_ylabel("Độ ẩm (%RH)")
    ax1.set_xlabel("Thời gian NHẬN do service ghi (giờ địa phương) — node chưa đồng bộ đồng hồ, ts của node là uptime")
    ax1.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax1.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8)
    ax1.set_title(f"{rows[0][0]}: {fmt(rx[0])} → {fmt(rx[-1])}  ({len(rows)} bản ghi)")
    ax1.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(out, dpi=120)
    print("Đã lưu biểu đồ:", out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="node01")
    ap.add_argument("--t0"); ap.add_argument("--t1")
    ap.add_argument("--last-hours", type=float)
    ap.add_argument("--plot")
    ap.add_argument("--quiet", action="store_true", help="không in từng dòng")
    a = ap.parse_args()

    if a.last_hours:
        t1 = time.time(); t0 = t1 - a.last_hours * 3600
    else:
        t0, t1 = parse_local(a.t0), parse_local(a.t1)

    rows = query(a.device, t0, t1)
    print(f"# Chạy lúc {fmt(time.time())}  DB={DB_PATH}")
    print(f"# device={a.device}  T0={fmt(t0)}  T1={fmt(t1)}")
    print("# SQL:", " ".join(SQL.split()))
    if not a.quiet:
        print("device_id,boot_id,seq,rx_time,temp,hum,quality")
        for r in rows:
            print(f"{r[0]},{r[1]},{r[2]},{fmt(r[3])},{r[4]},{r[5]},{r[6]}")
    counts = {}
    for r in rows:
        counts[r[6]] = counts.get(r[6], 0) + 1
    # dấu vân tay của tập (khóa + giá trị) để so trước/sau restart
    digest = hashlib.sha256("\n".join(f"{r[0]}|{r[1]}|{r[2]}|{r[4]}|{r[5]}" for r in rows).encode()).hexdigest()
    print(f"# TONG={len(rows)}  theo quality={counts}  SHA256={digest[:16]}")
    if a.plot and rows:
        plot(rows, a.plot)


if __name__ == "__main__":
    main()
