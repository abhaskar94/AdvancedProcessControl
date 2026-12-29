"""Service for the local Modeling Workbench page.

The dataset, the last result and the settings search are kept in memory and saved in data/session
(modeling-data.csv as uploaded, modeling.json for the rest) whenever they change, so a restart loses nothing.
The full results of a search's other rows are not saved; one is fitted again when it is asked for.
"""
import json
import os
import threading
import time

from .dataset import read_csv
from .models import catalog, run_safely
from .prep import FILTERS, SCALINGS

_lock = threading.RLock()
_dataset = None
_job = {"state": "empty", "message": "No data loaded."}
_result = None
_logs = []


# ---------------------------------------------------------------- saved session
def _session_dir():
    from apc.control import store
    return os.path.join(os.path.dirname(store.DIR), "session")


def _write(path, data, binary=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as f:
        f.write(data)
    os.replace(tmp, path)


def save_session():
    """Write the result, search, job and logs (the dataset is written when it is uploaded)."""
    with _lock:
        if _dataset is None:
            return
        d = {"data_name": _dataset.name, "saved": time.strftime("%Y-%m-%dT%H:%M:%S"), "job": _job, "result": _result,
             "logs": _logs[-200:], "search": _search}
        text = json.dumps(d)
    try:
        _write(os.path.join(_session_dir(), "modeling.json"), text)
    except OSError:
        pass


def restore_session():
    """At start: the dataset, result and search of the last session, if saved."""
    global _dataset, _job, _result, _logs, _search, _search_results
    folder = _session_dir()
    try:
        with open(os.path.join(folder, "modeling.json"), encoding="utf-8") as f:
            d = json.load(f)
        with open(os.path.join(folder, "modeling-data.csv"), "rb") as f:
            raw = f.read()
        ds = read_csv(d.get("data_name") or "dataset.csv", raw)
    except (OSError, ValueError):
        return False
    with _lock:
        _dataset, _result, _logs = ds, d.get("result"), list(d.get("logs") or [])
        job = d.get("job") or {"state": "ready", "message": "Data loaded."}
        if job.get("state") in ("fitting", "searching"):
            job = {"state": "complete" if _result else "ready", "message": "Stopped by a restart."}
        _job = job
        _search = d.get("search")
        _search_results = []
        if _search:
            if _search.get("state") == "running":
                _search["state"] = "stopped"
            _search_results = [None] * len(_search.get("rows") or [])
            if _search.get("shown") is not None and _result is not None and _search["shown"] < len(_search_results):
                _search_results[_search["shown"]] = _result
    return True


def snapshot():
    with _lock:
        return {"dataset": _dataset.summary() if _dataset else None,
                "job": dict(_job), "result": _result, "logs": list(_logs[-200:]),
                "libraries": catalog(), "search": search_snapshot(),
                "prep_options": {"filters": FILTERS, "scalings": SCALINGS}}


def upload(name, raw):
    global _dataset, _job, _result, _logs
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("CSV is larger than the 16 MB upload limit.")
    ds = read_csv(name or "dataset.csv", raw)
    if len(ds.t) < 30:
        raise ValueError("Choose a CSV with at least 30 usable rows.")
    with _lock:
        _dataset, _result, _logs = ds, None, []
        _job = {"state": "ready", "message": "Data loaded."}
    try:
        _write(os.path.join(_session_dir(), "modeling-data.csv"), raw, binary=True)
    except OSError:
        pass
    save_session()
    return ds.summary()


def series(names, t0=None, t1=None):
    with _lock:
        if _dataset is None:
            raise ValueError("Upload a CSV first.")
        selected = [n for n in names if n in _dataset.numeric]
        return _dataset.series(selected, t0, t1, points=1800)


_preview_cache = {}


def preview(req):
    """Raw and filtered trends at the sample time, for the Prepare step."""
    from .models import FitError
    from .prep import preview as _preview
    with _lock:
        if _dataset is None:
            raise ValueError("No data loaded.")
        ds = _dataset
    names = [n for n in req.get("names", []) if n in ds.numeric]
    Ts = float(req.get("Ts") or 0)
    if not Ts > 0:
        raise ValueError("The sample time must be above zero.")
    n = (float(ds.t[-1]) - float(ds.t[0])) / Ts
    if n > 200_000:
        raise ValueError(f"A {Ts:g} s sample time gives {int(n):,} samples. Use a longer sample time.")
    filters = req.get("filters") or {}
    key = (id(ds), tuple(names), Ts, repr(sorted((k, sorted(v.items())) for k, v in filters.items() if k in names)),
           req.get("t0"), req.get("t1"))
    if key in _preview_cache:
        return _preview_cache[key]
    try:
        out = _preview(ds, names, Ts, filters, req.get("t0"), req.get("t1"))
    except FitError as e:
        raise ValueError(str(e))
    if len(_preview_cache) > 40:
        _preview_cache.clear()
    _preview_cache[key] = out
    return out


def resampled(names, Ts, most):
    """The loaded data at a sample time, evenly spaced and never thinned: (name, t, X), at most the last `most` samples.
    None with no data loaded."""
    with _lock:
        ds = _dataset
    if ds is None:
        return None
    gone = [n for n in names if n not in ds.numeric]
    if gone:
        raise ValueError(f"The data in Modeling has no {', '.join(gone)}.")
    t0, t1 = float(ds.t[0]), float(ds.t[-1])
    grid, X = ds.resample(names, max(t0, t1 - (most - 1) * Ts), t1, Ts)
    return ds.name, grid, X


def train(req):
    global _job, _result, _logs
    with _lock:
        if _dataset is None:
            raise ValueError("Upload a CSV before fitting a model.")
        if _job.get("state") in ("fitting", "searching"):
            raise ValueError("A model fit or search is already running.")
        ds = _dataset
        _result, _logs = None, []
        _job = {"state": "fitting", "message": "Fitting…"}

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
                _job = {"state": "complete", "message": "Fit complete."}
            else:
                _job = {"state": "error", "message": out["error"]}
        save_session()

    threading.Thread(target=worker, name="model-fit", daemon=True).start()
    return {"ok": True, "message": "Model fit started."}


def save_model(name):
    """Save the model on the trends as a library-neutral model file for Simulation testing and Live control."""
    from apc.control import store
    with _lock:
        r, ds = _result, _dataset
    if r is None:
        raise ValueError("No model trained.")
    cm = r.get("control_model") or {}
    if cm.get("error"):
        raise ValueError(cm["error"])
    fits = lambda key: [m.get("fit") for m in (r["metrics"].get(key) or [])]
    d = dict(cm, source={"library": r["library"], "structure": r["structure"], "library_id": r["library_id"],
                         "structure_id": r["structure_id"], "params": r["params"], "Ts": r["Ts"],
                         "data": ds.name if ds else None, "train": r["train"], "val": r["val"], "test": r["test"],
                         "filters": r["prep"]["filters"], "scaling": r["prep"]["scaling"],
                         "fit_train": fits("train"), "fit_val": fits("val"), "fit_test": fits("test")})
    return store.save(d, name)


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
        save_session()

    threading.Thread(target=worker, name="model-search", daemon=True).start()
    return {"ok": True, "total": _search["total"]}


def stop_search():
    _stop.set()
    return {"ok": True}


def use_search_row(i):
    global _result, _job
    i = int(i)
    with _lock:
        if _search is None or not (0 <= i < len(_search_results)):
            raise ValueError("That search result is not available.")
        res, ds, row, req = _search_results[i], _dataset, _search["rows"][i], _search.get("request")
    if res is None:                                     # not kept over a restart: fit it again with its settings
        if not (req and row.get("ok") and ds is not None):
            raise ValueError("That search result is not available.")
        r = dict(req)
        r["params"] = {**(req.get("params") or {}), **(row.get("settings") or {})}
        out = run_safely(ds, r, lambda m: None)
        if not out["ok"]:
            raise ValueError(out["error"])
        res = out["result"]
    with _lock:
        _search_results[i] = res
        _result = res
        _search["shown"] = i
        _job = {"state": "complete", "message": "Search result shown on the trends."}
    save_session()
    return {"ok": True}
