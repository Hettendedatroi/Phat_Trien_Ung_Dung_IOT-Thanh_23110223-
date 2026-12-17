"""
Bài 5 — Thí nghiệm tải đồng thời: chạy truy vấn NẶNG lặp liên tục (kết nối đọc riêng)
trong lúc ingest_service.py vẫn ghi. Sau đó so sánh độ trễ ghi (write_ms) và tần suất ghi
giữa giai đoạn KHÔNG tải và CÓ tải.

  python load_test.py --baseline 300 --load 300
  (5 phút không tải, rồi 5 phút có tải; ingest_service phải đang chạy với dữ liệu thật)
"""
import argparse
import os
import sqlite3
import statistics
import threading
import time

DB_PATH = os.environ.get("DB_PATH", os.path.join("data", "greenhouse.db"))

# Quét toàn bộ bảng + tính trung bình theo phút + sắp xếp, nhân 50 lần bằng CTE để đủ "nặng"
HEAVY = """
WITH RECURSIVE k(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM k WHERE n < 50)
SELECT CAST(t.rx_time/60 AS INT) AS minute, AVG(t.temp), AVG(t.hum), COUNT(*)
FROM telemetry t, k
GROUP BY minute ORDER BY AVG(t.temp) DESC
"""


def heavy_reader(stop, out):
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    while not stop.is_set():
        t = time.time()
        db.execute(HEAVY).fetchall()
        out.append((time.time() - t) * 1000)
    db.close()


def write_stats(t0, t1):
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    rows = db.execute("SELECT rx_time, write_ms FROM telemetry WHERE rx_time>=? AND rx_time<? ORDER BY rx_time",
                      (t0, t1)).fetchall()
    db.close()
    w = [r[1] for r in rows if r[1] is not None]
    gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
    if not w:
        return "không có bản ghi mới trong giai đoạn này"
    w.sort()
    p95 = w[int(0.95 * (len(w) - 1))]
    return (f"bản ghi={len(rows)} ({len(rows) / ((t1 - t0) / 60):.1f}/phút)  "
            f"write_ms: median={statistics.median(w):.2f} p95={p95:.2f} max={max(w):.2f}  "
            f"khoảng cách giữa 2 bản ghi: max={max(gaps) if gaps else 0:.2f}s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", type=int, default=300)
    ap.add_argument("--load", type=int, default=300)
    ap.add_argument("--readers", type=int, default=2)
    a = ap.parse_args()

    print(f"[1] KHÔNG tải trong {a.baseline}s ...")
    b0 = time.time(); time.sleep(a.baseline); b1 = time.time()

    print(f"[2] CÓ tải: {a.readers} luồng truy vấn nặng trong {a.load}s ...")
    stop, qms = threading.Event(), []
    ths = [threading.Thread(target=heavy_reader, args=(stop, qms)) for _ in range(a.readers)]
    l0 = time.time()
    for t in ths: t.start()
    time.sleep(a.load)
    stop.set()
    for t in ths: t.join()
    l1 = time.time()

    print("\n=== KẾT QUẢ (dán vào README mục 4.3) ===")
    print("Không tải :", write_stats(b0, b1))
    print("Có tải    :", write_stats(l0, l1))
    if qms:
        print(f"Truy vấn nặng: {len(qms)} lần, median={statistics.median(qms):.0f} ms, max={max(qms):.0f} ms")


if __name__ == "__main__":
    main()
