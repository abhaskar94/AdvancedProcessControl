"""In-memory service for the local Modeling Workbench page."""
import threading

from .dataset import read_csv
from .models import catalog, run_safely

_lock = threading.RLock()
_dataset = None
_job = {"state": "empty", "message": "Upload a CSV to begin."}
_result = None
_logs = []


def snapshot():
    with _lock:
        return {"dataset": _dataset.summary() if _dataset else None,
                "job": dict(_job), "result": _result, "logs": list(_logs[-200:]),
                "libraries": catalog(), "search": search_snapshot()}


def upload(name, raw):
    global _dataset, _job, _result, _logs
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("CSV is larger than the 16 MB upload limit.")
    ds = read_csv(name or "dataset.csv", raw)
    if len(ds.t) < 30:
        raise ValueError("Choose a CSV with at least 30 usable rows.")
    with _lock:
        _dataset, _result, _logs = ds, None, []
        _job = {"state": "ready", "message": "Data loaded. Configure the model and train."}
    return ds.summary()


def series(names, t0=None, t1=None):
    with _lock:
        if _dataset is None:
            raise ValueError("Upload a CSV first.")
        selected = [n for n in names if n in _dataset.numeric]
        return _dataset.series(selected, t0, t1, points=1800)


def train(req):
    global _job, _result, _logs
    with _lock:
        if _dataset is None:
            raise ValueError("Upload a CSV before fitting a model.")
        if _job.get("state") in ("fitting", "searching"):
            raise ValueError("A model fit or search is already running.")
        ds = _dataset
        _result, _logs = None, []
        _job = {"state": "fitting", "message": "Preparing identification run…"}

    def log(message):
        with _lock:
            _logs.append(str(message))
            _job["message"] = str(message).splitlines()[-1][:240]

    def worker():
        global _job, _result
        out = run_safely(ds, req, log)
        with _lock:
            if out["ok"]:
                _result = out["result"]
                _job = {"state": "complete", "message": "Fit complete. Review validation metrics and model predictions."}
            else:
                _job = {"state": "error", "message": out["error"]}

    threading.Thread(target=worker, name="model-fit", daemon=True).start()
    return {"ok": True, "message": "Model fit started."}


# ---------------------------------------------------------------- settings search
_search = None            # {"state", "criterion", "target", "keys", "total", "rows", "request", ...}
_search_results = []      # full fit results, aligned with _search["rows"]
_stop = threading.Event()


def search_snapshot():
    with _lock:
        if _search is None:
            return None
        return {k: v for k, v in _search.items() if k != "request"} | {
            "library": _search["request"]["library"], "structure": _search["request"]["structure"],
            "outputs": _search["request"]["outputs"], "inputs": _search["request"]["inputs"],
            "Ts": _search["request"]["Ts"]}


def start_search(req):
    global _job, _search, _search_results, _logs
    from .models import FitError, combinations, search, _structure
    with _lock:
        if _dataset is None:
            raise ValueError("Upload a CSV before searching.")
        if _job.get("state") in ("fitting", "searching"):
            raise ValueError("A fit or search is already running.")
        _, st = _structure(req.get("library"), req.get("structure"))
        try:
            _, combos = combinations(st, req.get("grid") or {})
        except FitError as e:
            raise ValueError(str(e))
        ds = _dataset
        _stop.clear()
        _search = {"state": "running", "total": len(combos), "done": 0, "rows": [], "request": req,
                   "criterion": req.get("criterion", "AIC"), "target": req.get("target") or None, "best": None,
                   "shown": None}
        _search_results, _logs = [], []
        _job = {"state": "searching", "message": f"Searching {len(combos)} combinations…"}

    def log(message):
        with _lock:
            _logs.append(str(message))
            _job["message"] = str(message).splitlines()[-1][:240]

    def progress(row, res):
        with _lock:
            _search["rows"].append(row)
            _search_results.append(res)
            _search["done"] = len(_search["rows"])
            ok = [r for r in _search["rows"] if r.get("score") is not None]
            _search["best"] = min(ok, key=lambda r: r["score"])["i"] if ok else None
            _job["message"] = f"Search {_search['done']} of {_search['total']} done"

    def worker():
        global _job, _result
        try:
            search(ds, req, log, progress, _stop.is_set)
            err = None
        except Exception as e:                                    # bad request or library failure
            err = str(e)[:300]
        with _lock:
            best = _search["best"]
            stopped = _stop.is_set()
            _search["state"] = "error" if err else "stopped" if stopped else "complete"
            if best is not None:
                _result = _search_results[best]
                _search["shown"] = best
            if err:
                _job = {"state": "error", "message": err}
            elif best is None:
                _job = {"state": "error", "message": "No combination gave a usable model. See the search results."}
            else:
                n = _search["done"]
                _job = {"state": "complete", "message": f"Search {'stopped' if stopped else 'complete'}: "
                        f"best of {n} by {_search['criterion']} is on the trends."}

    threading.Thread(target=worker, name="model-search", daemon=True).start()
    return {"ok": True, "total": _search["total"]}


def stop_search():
    _stop.set()
    return {"ok": True}


def use_search_row(i):
    global _result, _job
    with _lock:
        if _search is None or not (0 <= int(i) < len(_search_results)) or _search_results[int(i)] is None:
            raise ValueError("That search result is not available.")
        _result = _search_results[int(i)]
        _search["shown"] = int(i)
        _job = {"state": "complete", "message": "Search result shown on the trends."}
        return {"ok": True}
