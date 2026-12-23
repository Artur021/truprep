"""Локальный сервер окна программы.

    python -m truprep.app            запустить и открыть окно
    python -m truprep.app --no-window  только сервер (для проверки)

Сервер слушает только 127.0.0.1 — снаружи компьютера он не виден.
Если программа уже запущена, второй запуск просто открывает её окно,
а не висит и не мешает первой (в отличие от CAMbridge).
"""
from __future__ import annotations

import json
import mimetypes
import multiprocessing
import os
import string
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .session import Session

PORT = 4790
STATIC = Path(__file__).resolve().parent / "static"
if getattr(sys, "frozen", False):                      # внутри .exe (PyInstaller)
    STATIC = Path(sys._MEIPASS) / "truprep" / "app" / "static"

SESSION: Session | None = None


def desktop() -> Path:
    for p in (Path.home() / "Desktop", Path.home() / "Рабочий стол", Path.home()):
        if p.exists():
            return p
    return Path.home()


def default_input() -> Path:
    p = desktop() / "print TRUMPF"
    return p if p.exists() else desktop()


def browse(path: str) -> dict:
    if not path:
        path = str(default_input())
    if path == "::drives":
        drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
        return {"path": "", "parent": "", "dirs": drives, "files": []}
    p = Path(path)
    if not p.is_dir():
        p = p.parent
    dirs, files = [], []
    try:
        for e in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
            if e.name.startswith("."):
                continue
            if e.is_dir():
                dirs.append(e.name)
            elif e.suffix.lower() == ".stl":
                files.append({"name": e.name, "size": e.stat().st_size,
                              "mtime": time.strftime("%d.%m %H:%M", time.localtime(e.stat().st_mtime))})
    except PermissionError:
        pass
    parent = str(p.parent) if p.parent != p else ("::drives" if os.name == "nt" else "")
    return {"path": str(p), "parent": parent, "dirs": dirs, "files": files}


class Handler(BaseHTTPRequestHandler):
    server_version = "truprep"

    def log_message(self, *a):          # без шума в консоли
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        try:
            if u.path == "/api/ping":
                return self._json({"app": "truprep"})
            if u.path == "/api/status":
                return self._json(SESSION.status)
            if u.path == "/api/scene":
                return self._json(SESSION.scene())
            if u.path == "/api/browse":
                return self._json(browse(q.get("path", "")))
            if u.path == "/api/defaults":
                return self._json({"input": str(default_input()),
                                   "output": str(desktop() / time.strftime("truprep_%Y_%m_%d_%H_%M"))})
            if u.path.startswith("/api/gaps/"):
                return self._json(SESSION.gaps(int(u.path.rsplit("/", 1)[1])))
            if u.path == "/api/probe":
                return self._json(SESSION.probe(q["part"], q["x"], q["y"], q.get("ignore"), q.get("z")))
            if u.path.startswith("/api/mesh/"):
                return self._send(200, SESSION.mesh_bytes(int(u.path.rsplit("/", 1)[1])),
                                  "application/octet-stream")
            path = u.path.lstrip("/") or "index.html"
            f = (STATIC / path).resolve()
            if STATIC.resolve() not in f.parents or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if f.suffix == ".js":
                ctype = "text/javascript; charset=utf-8"
            return self._send(200, f.read_bytes(), ctype)
        except Exception as ex:
            return self._json({"ok": False, "message": f"{type(ex).__name__}: {ex}"}, 500)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        b = self._body()
        s = SESSION
        try:
            act = u.path.removeprefix("/api/")
            if act == "load":
                s.load(b["files"])
                return self._json({"ok": True})
            if act == "add":
                s.add(b["files"])
                return self._json({"ok": True})
            if act == "clear":
                return self._json(s.clear())
            if act == "autolayout":
                s.auto_layout()
                return self._json({"ok": True})
            if act == "build":
                return self._json(s.build(b["out"], bool(b.get("overwrite"))))
            if act == "add_support":
                return self._json(s.add_support(b["part"], b["x"], b["y"], b.get("ribs", True), b.get("z")))
            if act == "remove_support":
                return self._json(s.remove_support(b["part"], b["index"], b.get("ribs", True)))
            if act == "move_support":
                return self._json(s.move_support(b["part"], b["index"], b["x"], b["y"], b.get("ribs", True), b.get("z")))
            if act == "finish_supports":
                return self._json(s.finish_supports(b.get("part")))
            if act == "undo":
                return self._json(s.undo())
            if act == "redo":
                return self._json(s.redo())
            if act == "orient":
                return self._json(s.orient(b["part"], b["axis"], b["deg"]))
            if act == "orient_reset":
                return self._json(s.orient_reset(b["part"]))
            if act == "move":
                return self._json(s.move(b["part"], b["dx"], b["dy"]))
            if act == "rotate":
                return self._json(s.rotate(b["part"], b.get("deg"), b.get("absolute")))
            if act == "tilt":
                return self._json(s.tilt(b["part"], b["axis"], b["deg"]))
            if act == "regenerate":
                return self._json(s.regenerate(b["part"]))
            if act == "remove_part":
                return self._json(s.remove_part(b["part"]))
            if act == "open_folder":
                p = b.get("path") or s.last_output
                if p and os.name == "nt":
                    os.startfile(p)          # noqa: проводник Windows
                return self._json({"ok": True})
            return self._json({"ok": False, "message": "неизвестная команда"}, 404)
        except RuntimeError as ex:
            return self._json({"ok": False, "message": str(ex)}, 409)
        except Exception as ex:
            return self._json({"ok": False, "message": f"{type(ex).__name__}: {ex}"}, 500)


def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1) as r:
            return json.loads(r.read()).get("app") == "truprep"
    except Exception:
        return False


def _may_close():
    """Окно закрывают: спросить, если пропадёт несохранённая работа. False — не закрывать."""
    text = SESSION.unsaved() if SESSION else ""
    if not text or os.name != "nt":
        return True
    import ctypes
    u = ctypes.windll.user32
    # «Да/Нет» с предупреждением, по умолчанию «Нет»
    return u.MessageBoxW(u.GetForegroundWindow(), text + "\n\nЗакрыть программу?", "truprep", 0x4 | 0x30 | 0x100) == 6


def serve(port: int = PORT, window: bool = True, workers: int | None = None):
    global SESSION
    if _already_running(port):
        webbrowser.open(f"http://127.0.0.1:{port}/")
        return
    SESSION = Session(workers)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:                         # порт занят чужой программой — берём свободный
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"truprep: {url}")
    if not window:
        httpd.serve_forever()
        return
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        import webview                      # pywebview: отдельное окно без браузера
        win = webview.create_window("truprep — подготовка печати TruPrint 1000", url,
                                    width=1500, height=950, min_size=(1100, 700))
        win.events.closing += _may_close
        webview.start()
    except ImportError:
        webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass


def _log_to_file():
    """В .exe без консоли stdout/stderr нет — пишем журнал в файл, чтобы было что прислать при сбое."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "truprep"
    base.mkdir(parents=True, exist_ok=True)
    f = open(base / "truprep.log", "a", encoding="utf-8", buffering=1)
    f.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} запуск ===\n")
    sys.stdout = sys.stdout or f
    sys.stderr = sys.stderr or f


def main(argv=None):
    multiprocessing.freeze_support()
    _log_to_file()
    argv = sys.argv[1:] if argv is None else argv
    port = PORT
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])
    serve(port, window="--no-window" not in argv)


if __name__ == "__main__":
    main()
