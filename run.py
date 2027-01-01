#!/usr/bin/env python3
"""Khởi động tool tại 127.0.0.1 và mở trình duyệt.  python run.py [--port 8765] [--no-browser]"""
import argparse
import glob
import os
import socket
import threading
import webbrowser

import uvicorn

from app.main import create_app

ROOT = os.path.dirname(os.path.abspath(__file__))


def load_env(path):
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            if sep and value and not key.startswith("#"):
                if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                os.environ.setdefault(key.strip(), value)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    load_env(os.path.join(ROOT, ".env"))
    jobs = os.path.join(ROOT, "jobs")

    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", a.port))
    except OSError:
        raise SystemExit(f"Cổng {a.port} đang được dùng. Tool đã chạy rồi? Hoặc chọn cổng khác bằng --port.")
    # Giữ được cổng nghĩa là không còn server cũ, nên khóa job còn lại là của lần tắt giữa chừng.
    for lock in glob.glob(os.path.join(jobs, "*", ".lock")):
        os.unlink(lock)

    url = f"http://127.0.0.1:{a.port}/"
    print("Tool đang chạy tại", url, "(Ctrl+C để dừng)")
    if not a.no_browser:
        threading.Timer(1, webbrowser.open, (url,)).start()
    config = uvicorn.Config(create_app(jobs, a.port), access_log=False, log_level="warning")
    uvicorn.Server(config).run(sockets=[sock])


if __name__ == "__main__":
    main()
