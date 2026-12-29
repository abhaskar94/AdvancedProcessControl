"""The controller file: one controller for one process, in one JSON file (format apc-deployable/1, or /2 with an estimator).

It holds the process endpoint, a full copy of the model, the Kalman filter if it uses one, the signals (which tag each variable uses, and its smoothing),
the tuning and the setpoints. It holds no passwords and none of the go-live confirmations: a loaded controller is
always Off, and the person checks the signals, the start values and Advisory again before closing the loop.
Loading never replaces anything: if the model is already here with other settings, the file's copy is added next to it.
"""
import hashlib
import json
import math
import os
import re
import time
from urllib.parse import urlsplit, urlunsplit

from . import live as L
from . import estimator, store
from .lti import check
from .simulator import Sim

FORMAT = "apc-deployable/1"
FORMAT_EST = "apc-deployable/2"          # with an estimator: a tool that has none refuses the file instead of dropping it
ALGORITHM = "apc-linear-mpc/1"


def _sha(d):
    return hashlib.sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


_model_sha = store.model_sha


def _no_login(endpoint):
    """The endpoint without a user name or password."""
    u = urlsplit(endpoint or "")
    return urlunsplit((u.scheme, u.netloc.rsplit("@", 1)[-1], u.path, "", ""))


def export(live):
    """The open controller as (file name, dictionary)."""
    tags, _, status = live.tags()
    byid = {t["id"]: t for t in tags}

    def tag(row):
        if not row.get("tag"):
            return None
        t = byid.get(row["tag"])
        return {"id": row["tag"]} if t is None else {
            "id": t["id"], "path": t["path"], "units": t["unit"], "range": [t["lo"], t["hi"]], "writable": t["writable"]}

    with live.lock:
        c, model = live.cfg, dict(live.model_d)
        endpoint = live.link.endpoint if status == "connected" else (live.endpoint or live.link.endpoint)
        d = {"format": FORMAT, "name": model.get("name") or model.get("id"), "saved": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "process": {"endpoint": _no_login(endpoint)},
             "model": model, "model_sha256": _model_sha(model),
             "signals": {"mvs": [{"name": r["name"], "role": r["role"], "tag": tag(r)} for r in c["mvs"]],
                         "cvs": [{"name": r["name"], "smooth_s": r.get("smooth") or 0.0, "tag": tag(r)} for r in c["cvs"]]},
             "controller": {"algorithm": ALGORITHM, "P": c["P"], "M": c["M"],
                            "mvs": [{k: r[k] for k in ("name", "auto", "lo", "hi", "dmax", "wmove")} for r in c["mvs"]],
                            "cvs": [{"name": r["name"], "wsp": r["wsp"], "tau_s": r["tau"], "lo": r["lo"], "hi": r["hi"]}
                                    for r in c["cvs"]]},
             "setpoints": {"track": bool(c.get("track", True)), "cvs": {r["name"]: r["sp"] for r in c["cvs"]}}}
        if live.est_d is not None:
            d["format"], d["estimator"] = FORMAT_EST, dict(live.est_d)
    fn = re.sub(r"[^A-Za-z0-9_-]+", "-", d["name"]).strip("-")[:60] or "controller"
    return f"{fn}.controller.json", d


def _rows(d, part, group, names, where):
    """The file's rows for a group, by variable name; every model variable must be there once."""
    rows = d.get(part, {}).get(group)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows) or sorted(str(r.get("name")) for r in rows) != sorted(names):
        raise ValueError(f"The controller file's {where} do not match its model.")
    return {r["name"]: r for r in rows}


def _build(link, d, model):
    """A controller, Off, with the file's settings. Every value goes through the same checks as one typed on the page."""
    new = L.Live(link, model)
    ctrl, sps = d["controller"], d.get("setpoints") or {}
    if ctrl.get("algorithm") != ALGORITHM:
        raise ValueError(f"The controller file needs a controller this tool does not have ({ctrl.get('algorithm')}).")
    mv_s, cv_s = _rows(d, "signals", "mvs", new.model.inputs, "signals"), _rows(d, "signals", "cvs", new.model.outputs, "signals")
    mv_c, cv_c = _rows(d, "controller", "mvs", new.model.inputs, "settings"), _rows(d, "controller", "cvs", new.model.outputs, "settings")
    if not all(isinstance(ctrl.get(k), int) for k in ("P", "M")):
        raise ValueError("The controller file has no prediction or control horizon.")
    values = sps.get("cvs") or {}
    patch = {"P": ctrl.get("P"), "M": ctrl.get("M"), "mvs": {}, "cvs": {}}
    for j, name in enumerate(new.model.inputs):
        r = mv_c[name]
        patch["mvs"][j] = {"role": mv_s[name].get("role"), "auto": bool(r.get("auto")), **{k: r.get(k) for k in ("lo", "hi", "dmax", "wmove")}}
    for c, name in enumerate(new.model.outputs):
        r = cv_c[name]
        patch["cvs"][c] = {"wsp": r.get("wsp"), "tau": r.get("tau_s"), "lo": r.get("lo"), "hi": r.get("hi"), "sp": values.get(name)}
    try:
        Sim.update(new, patch)
        for group, sig in (("mvs", mv_s), ("cvs", cv_s)):
            for row in new.cfg[group]:
                t = sig[row["name"]].get("tag")
                row["tag"] = str(t["id"]) if t and t.get("id") else None
        for row in new.cfg["cvs"]:
            row["smooth"] = float(cv_s[row["name"]].get("smooth_s") or 0)
            if not math.isfinite(row["smooth"]) or row["smooth"] < 0:
                raise ValueError(f"{row['name']}: smoothing is zero or more seconds.")
    except (TypeError, KeyError, AttributeError) as e:
        raise ValueError(f"The controller file has a setting that can't be read ({e}).")
    new.cfg["track"] = bool(sps.get("track", True))
    e = d.get("estimator")
    if e is not None:
        estimator.check(e)
        if e["model_sha256"] != d["model_sha256"]:
            raise ValueError("The estimator in this controller file was built for another model.")
        try:
            estimator.Kalman(new.model, e)
        except (TypeError, KeyError) as err:
            raise ValueError(f"The estimator in this controller file can't be read ({err}).")
        new.use_estimator(estimator.keep(e))
    return new


def _settings(live):
    return {g: [{k: r.get(k) for k in ("name", *L.KEEP[g]) if k != "sp"} for r in live.cfg[g]] for g in L.KEEP} | {
        "P": live.cfg["P"], "M": live.cfg["M"], "est": estimator.sha(live.est_d) if live.est_d else None}


def read(text):
    """Check a controller file; returns (dictionary, its checksum)."""
    try:
        d = json.loads(text)
    except (TypeError, ValueError):
        raise ValueError("The file is not JSON.")
    if not isinstance(d, dict) or d.get("format") not in (FORMAT, FORMAT_EST):
        raise ValueError("Not a controller file from this tool.")
    if not all(isinstance(d.get(k), dict) for k in ("model", "signals", "controller", "process")):
        raise ValueError("The controller file is incomplete.")
    check(d["model"])
    if d.get("model_sha256") != _model_sha(d["model"]):
        raise ValueError("The model in this controller file has been changed since it was saved.")
    return d, _sha(d)


def load(link, text, keep_changes=False):
    """Open a controller file in Live control, Off. keep_changes: if this same file was loaded here before, open that
    controller with whatever was changed since (used at start, so a restart keeps the changes made on the device)."""
    d, sha = read(text)
    try:
        old = L.current()
    except ValueError:
        old = None
    if old is not None and old.mode != "off":
        raise ValueError("Switch the controller off before loading a controller file.")
    endpoint = _no_login(d["process"].get("endpoint"))
    if link.status != "disconnected" and endpoint and _no_login(link.endpoint) != endpoint:
        raise ValueError(f"Disconnect from {_no_login(link.endpoint)} first: this controller is for {endpoint}.")
    model = {k: v for k, v in d["model"].items() if k not in ("id", "saved")}
    new = _build(link, d, dict(model, id="file"))
    mid = None
    for m in store.listing():                                  # the same model, already here?
        have = store.load(m["id"])
        if _model_sha(have) != d["model_sha256"]:
            continue
        there = L.Live(link, have)
        if not L.restore_cfg(there):
            mid = mid or m["id"]                               # saved but never used on a process: use it
        elif (keep_changes and (there.source or {}).get("sha256") == sha) or _settings(there) == _settings(new):
            mid = m["id"]
            if keep_changes:
                new = there                                    # with the changes made here
            break
    added = mid is None
    if added:
        mid = store.save(model, d.get("name"))["id"]
    new.model_d = store.load(mid)
    new.source = {"name": str(d.get("name"))[:120], "saved": d.get("saved"), "sha256": sha}
    new.endpoint = endpoint
    L.save_cfg(new)
    L.forget()
    L.load(link, mid)
    return {"ok": True, "model": mid, "added": added, "endpoint": endpoint, "name": new.source["name"]}


def load_path(link, path):
    with open(os.path.abspath(path), encoding="utf-8") as f:
        return load(link, f.read(), keep_changes=True)
