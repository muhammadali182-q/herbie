import csv
import json
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "autoscaler"))

import run

PAGE = Path(__file__).with_name("index.html")


def read_rows(path):
    with open(path, newline="") as f:
        rows = []
        for row in csv.DictReader(f):
            try:
                rows.append({k: float(v) for k, v in row.items()})
            except (TypeError, ValueError):
                pass
        return rows


def collect():
    runs, latest = {}, None
    files = sorted(
        (Path("artifacts") / "autoscaler").glob("autoscaler-*.csv"),
        key=lambda p: p.stat().st_mtime,
    )
    for path in files:
        rows = read_rows(path)
        if not rows:
            continue
        policy = path.name.split("-")[1]
        a = run.parse([policy])
        latest = {
            "file": path.name, "policy": policy, "rows": rows, "length": a.seconds,
            "running": time.time() - path.stat().st_mtime < 30 and rows[-1]["t"] < a.seconds - 10,
        }
        if rows[-1]["t"] >= a.seconds - 20:
            summary = run.summarise(rows, a)
            day = [r | {"t": r["t"] - a.day} for r in rows if r["t"] >= a.day]
            runs[policy] = {"file": path.name, "rows": day, "summary": summary}
    result = Path("mapreduce-result.json")
    try:
        mapreduce = json.loads(result.read_text())
        mapreduce.pop("chargers", None)
    except (OSError, ValueError):
        mapreduce = None
    return {"live": latest, "runs": runs, "mapreduce": mapreduce}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/data":
            body, kind = json.dumps(collect()).encode(), "application/json"
        elif self.path == "/":
            body, kind = PAGE.read_bytes(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 8050), Handler)
    print("Dashboard: http://127.0.0.1:8050  (Ctrl+C to stop)")
    if "--no-open" not in sys.argv:
        webbrowser.open("http://127.0.0.1:8050")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
