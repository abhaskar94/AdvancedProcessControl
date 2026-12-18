"""Web server for the APC tool: the pages, the Modeling Workbench API and the process connection (standard library only)."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}
PAGES = {"/": "home.html", "/modeling": "modeling.html", "/estimation": "estimation.html",
         "/simulation": "simulation.html", "/live": "live.html"}


def make_handler(link):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):      # keep the console quiet
            pass

        def _send(self, body, ctype, status=200, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status=200):
            self._send(json.dumps(obj, default=float).encode(), "application/json", status)

        def _file(self, name):
            path = os.path.normpath(os.path.join(WEB_DIR, name))
            if not path.startswith(WEB_DIR) or not os.path.isfile(path):
                return self._json({"error": "Not found"}, 404)
            with open(path, "rb") as f:
                self._send(f.read(), TYPES.get(os.path.splitext(path)[1], "application/octet-stream"))

        def do_GET(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            try:
                if url.path in PAGES:
                    return self._file(PAGES[url.path])
                if url.path == "/process":      # the old Process page is now part of Live control
                    return self._send(b"", "text/plain", 301, {"Location": "/live"})
                if url.path.startswith("/web/"):
                    return self._file(url.path[len("/web/"):])
                if url.path == "/api/process/state":
                    return self._json(link.snapshot())
                if url.path == "/api/process/recording.csv":
                    return self._send(link.recording_csv().encode("utf-8"), "text/csv; charset=utf-8",
                                      extra={"Content-Disposition": 'attachment; filename="opcua-recording.csv"'})
                if url.path == "/api/models":
                    from apc.control import store
                    return self._json({"models": store.listing()})
                if url.path.startswith("/api/models/"):
                    from apc.control import store
                    d = store.load(url.path.rsplit("/", 1)[1])
                    fn = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in (d.get("name") or d["id"]))[:80]
                    return self._send(json.dumps(d, indent=1).encode(), "application/json",
                                      extra={"Content-Disposition": f'attachment; filename="{fn}.json"'})
                if url.path == "/api/sim/state":
                    from apc.control import simulator
                    return self._json(simulator.state(int(q["since"][0]) if q.get("since") else None))
                if url.path == "/api/sim/steps":
                    from apc.control import simulator
                    return self._json(simulator.current().step_responses())
                if url.path == "/api/live/state":
                    from apc.control import live
                    return self._json(live.state(int(q["since"][0]) if q.get("since") else None))
                if url.path == "/api/live/transfer":
                    from apc.control import live
                    return self._json(live.transfer_review(link, (q.get("model") or [""])[0]))
                if url.path == "/api/live/summary":
                    from apc.control import live
                    return self._json(live.summary())
                if url.path == "/api/live/steps":
                    from apc.control import live
                    return self._json(live.current().step_responses())
                if url.path == "/api/modeling/state":
                    from modelling.workbench.service import snapshot
                    return self._json(snapshot())
                if url.path == "/api/modeling/data":
                    from modelling.workbench.service import series
                    names = [n for n in q.get("names", [""])[0].split(",") if n]
                    return self._json(series(names, float(q["t0"][0]) if q.get("t0") else None,
                                             float(q["t1"][0]) if q.get("t1") else None))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            self._json({"error": "Not found"}, 404)

        def do_POST(self):
            url = urlparse(self.path)
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n > 16 * 1024 * 1024 + 100_000:
                    return self._json({"error": "Request is larger than the 16 MB upload limit."}, 413)
                body = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, json.JSONDecodeError):
                return self._json({"error": "The request wasn't valid JSON"}, 400)
            try:
                if url.path == "/api/process/connect":
                    link.connect(body.get("endpoint", ""))
                    return self._json({"ok": True})
                if url.path == "/api/process/disconnect":
                    link.disconnect()
                    return self._json({"ok": True})
                if url.path == "/api/process/write":
                    return self._json({"ok": True, "value": link.write(body.get("id"), body.get("value"))})
                if url.path == "/api/process/recording/clear":
                    link.clear_recording()
                    return self._json({"ok": True})
                if url.path == "/api/process/recording/to-modeling":
                    from modelling.workbench.service import upload
                    summary = upload("OPC UA recording.csv", link.recording_csv(min_rows=30).encode("utf-8"))
                    return self._json({"ok": True, "dataset": summary})
                if url.path == "/api/modeling/upload":
                    from modelling.workbench.service import upload
                    name, content = body.get("name", "dataset.csv"), body.get("csv", "")
                    if not isinstance(content, str):
                        raise ValueError("CSV content must be text.")
                    summary = upload(name, content.encode("utf-8-sig"))
                    return self._json({"ok": True, "dataset": summary})
                if url.path == "/api/modeling/preview":
                    from modelling.workbench.service import preview
                    return self._json(preview(body))
                if url.path == "/api/modeling/train":
                    from modelling.workbench.service import train
                    return self._json(train(body))
                if url.path == "/api/modeling/search":
                    from modelling.workbench.service import start_search
                    return self._json(start_search(body))
                if url.path == "/api/modeling/search/stop":
                    from modelling.workbench.service import stop_search
                    return self._json(stop_search())
                if url.path == "/api/modeling/save":
                    from modelling.workbench.service import save_model
                    return self._json({"ok": True, "model": save_model(body.get("name"))})
                if url.path == "/api/models/import":
                    from apc.control import store
                    return self._json({"ok": True, "model": store.import_file(body.get("text", ""), body.get("name"))})
                if url.path == "/api/models/delete":
                    from apc.control import store
                    return self._json(store.delete(body.get("id")))
                if url.path == "/api/sim/load":
                    from apc.control import simulator
                    return self._json(simulator.load(body.get("model"), body.get("plant")))
                if url.path == "/api/sim/control":
                    from apc.control import simulator
                    simulator.control(body.get("action"), body.get("speed"), body.get("mode"))
                    return self._json({"ok": True})
                if url.path == "/api/sim/update":
                    from apc.control import simulator
                    return self._json(simulator.update(body))
                if url.path == "/api/live/load":
                    from apc.control import live
                    return self._json(live.load(link, body.get("model")))
                if url.path == "/api/live/transfer":
                    from apc.control import live
                    return self._json(live.transfer(link, body.get("model"), bool(body.get("overwrite", True))))
                if url.path == "/api/live/confirm":
                    from apc.control import live
                    return self._json(live.current().confirm(body.get("step"), bool(body.get("ok", True))))
                if url.path == "/api/live/from-sim":
                    from apc.control import live
                    return self._json(live.from_sim())
                if url.path == "/api/live/mode":
                    from apc.control import live
                    live.current().set_mode(body.get("mode"))
                    return self._json({"ok": True})
                if url.path == "/api/live/update":
                    from apc.control import live
                    return self._json(live.current().update(body))
                if url.path == "/api/modeling/search/use":
                    from modelling.workbench.service import use_search_row
                    return self._json(use_search_row(body.get("index", -1)))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except TimeoutError:
                return self._json({"error": "The process did not answer in time."}, 504)
            self._json({"error": "Not found"}, 404)

    return Handler


class QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # a browser closing a tab or reloading drops its connection; that is normal, not an error
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionError, OSError)):
            return
        super().handle_error(request, client_address)


def serve(link, host="127.0.0.1", port=8820):
    httpd = QuietServer((host, port), make_handler(link))
    httpd.daemon_threads = True
    return httpd
