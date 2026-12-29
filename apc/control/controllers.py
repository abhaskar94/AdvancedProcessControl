"""Saved controllers: everything Live control needs to start again, under one name (data/controllers/<id>.json).

A saved controller holds a controller file (deployable.py: endpoint, model, Kalman filter, tags, tuning, setpoints), how
often to read the process, and whether its tuning and signals had been checked. Opening one brings all of it back and
connects to its process. It always opens Off: the start values are confirmed again and nothing is written until then.
"""
import json
import os
import re
import threading
import time

from . import deployable as D
from . import live as L
from . import store

FORMAT = "apc-controller/1"
_lock = threading.Lock()
_cache = {"key": None, "all": []}


def _dir():
    return os.path.join(os.path.dirname(store.DIR), "controllers")


def _path(cid):
    if not re.fullmatch(r"c-[0-9]{8}-[0-9]{6}(-[0-9]+)?", str(cid)):
        raise ValueError("Unknown controller.")
    return os.path.join(_dir(), f"{cid}.json")


def _norm(v):
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return round(float(v), 9) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def _print(live):
    """What makes a controller this one: its settings; the setpoints too, unless they follow the process until the start."""
    with live.lock:
        track = bool(live.cfg.get("track", True))
        sps = None if track else [r["sp"] for r in live.cfg["cvs"]]
        return json.dumps(_norm({**D._settings(live), "track": track, "sp": sps}), sort_keys=True)


def _write(rec):
    os.makedirs(_dir(), exist_ok=True)
    with open(_path(rec["id"]) + ".tmp", "w", encoding="utf-8") as f:
        json.dump(rec, f, indent=1, default=float)
    os.replace(_path(rec["id"]) + ".tmp", _path(rec["id"]))
    _cache["key"] = None


def _read(cid):
    try:
        with open(_path(cid), encoding="utf-8") as f:
            rec = json.load(f)
    except FileNotFoundError:
        raise ValueError("That controller is no longer saved.")
    if rec.get("format") != FORMAT:
        raise ValueError("Not a saved controller from this tool.")
    return rec


def listing():
    with _lock:
        try:
            key = (_dir(), os.stat(_dir()).st_mtime_ns)
        except OSError:
            return []
        if _cache["key"] != key:
            out = []
            for fn in sorted(os.listdir(_dir()), reverse=True):
                if fn.endswith(".json"):
                    try:
                        with open(os.path.join(_dir(), fn), encoding="utf-8") as f:
                            r = json.load(f)
                        d = r["file"]
                        out.append({"id": r["id"], "name": r["name"], "saved": r["saved"], "model": d["name"],
                                    "endpoint": d["process"].get("endpoint"), "filter": (d.get("estimator") or {}).get("name"),
                                    "print": r["print"], "read_every_s": r["read_every_s"]})
                    except (OSError, ValueError, KeyError, TypeError):
                        continue
            _cache.update(key=key, all=sorted(out, key=lambda r: r["saved"], reverse=True))
        return list(_cache["all"])


def state(live):
    """For the page: the saved controllers, which one is open and whether it was changed since."""
    rows = listing()
    cid = (live.source or {}).get("controller") if live is not None else None
    now = next((r for r in rows if r["id"] == cid), None)
    return {"controllers": [{k: v for k, v in r.items() if k != "print"} for r in rows],
            "controller": None if now is None else {"id": cid, "name": now["name"], "changed":
                                                    now["print"] != _print(live) or abs(now["read_every_s"] - live.link.poll_s) > 1e-9}}


def save(live, name, cid=None):
    """Save the open controller under a name; cid: over that saved controller."""
    name = str(name or "").strip()[:120]
    if not name:
        raise ValueError("A name is needed.")
    if any(r["name"] == name and r["id"] != cid for r in listing()):
        raise ValueError("Another saved controller has this name.")
    _, d = D.export(live)
    if not d["process"].get("endpoint"):
        raise ValueError("Connect to the process first: the controller is saved with its address.")
    with _lock:
        if cid:
            _read(cid)
        else:
            base = time.strftime("c-%Y%m%d-%H%M%S")
            cid, n = base, 1
            while os.path.exists(_path(cid)):
                n += 1
                cid = f"{base}-{n}"
        with live.lock:
            checked = {k: bool(live.guide[k]) for k in ("tuning", "signals")}
        rec = {"format": FORMAT, "id": cid, "name": name, "saved": time.strftime("%Y-%m-%dT%H:%M:%S"), "print": _print(live),
               "read_every_s": live.link.poll_s, "checked": checked, "file": d}
        _write(rec)
    live.source = {"name": name, "saved": rec["saved"], "sha256": D._sha(d), "controller": cid}
    live.endpoint = d["process"]["endpoint"]
    L.save_cfg(live)
    return {"ok": True, "id": cid, "name": name}


def delete(cid):
    with _lock:
        if os.path.exists(_path(cid)):
            os.remove(_path(cid))
        _cache["key"] = None
    return {"ok": True}


def open_(link, cid, replace=False):
    """Bring a saved controller back in Live control, Off, and connect to its process.

    Returns {"ask": why} instead when that would lose settings that are not saved in any controller."""
    rec = _read(cid)
    d, sha = D.read(json.dumps(rec["file"]))
    try:
        old = L.current()
    except ValueError:
        old = None
    if old is not None and old.mode != "off":
        raise ValueError("Switch the controller off before opening another one.")
    model = {k: v for k, v in d["model"].items() if k not in ("id", "saved")}
    new = D._build(link, d, dict(model, id="file"))
    same = [m["id"] for m in store.listing() if D._model_sha(store.load(m["id"])) == d["model_sha256"]]
    mid = d["model"].get("id") if d["model"].get("id") in same else same[0] if same else None
    if mid is not None and not replace:
        there = L.Live(link, store.load(mid))
        if L.restore_cfg(there):
            p = _print(there)
            if p != _print(new) and all(p != r["print"] for r in listing()):
                return {"ok": False, "ask": f"Live control has other settings for {there.model_d.get('name')} that are not in any saved controller. "
                                            "They will be replaced."}
    if mid is None:
        mid = store.save(model, d.get("name"))["id"]
    new.model_d = store.load(mid)
    new.source = {"name": rec["name"], "saved": rec["saved"], "sha256": sha, "controller": cid}
    new.endpoint = D._no_login(d["process"].get("endpoint"))
    L.save_cfg(new)
    L.forget()
    L.load(link, mid)
    live = L.current()
    with live.lock:
        live.guide.update({k: bool(rec["checked"].get(k)) for k in ("tuning", "signals")})
    link.set_poll(rec["read_every_s"])
    if new.endpoint and (link.status == "disconnected" or D._no_login(link.endpoint) != new.endpoint):
        link.connect(new.endpoint)
    return {"ok": True, "model": mid, "name": rec["name"], "endpoint": new.endpoint}
