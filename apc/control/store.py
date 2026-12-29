"""Saved models: one JSON file each, in data/models next to the program (kept out of git)."""
import hashlib
import json
import os
import re
import threading
import time

from .lti import FORMAT, LinearModel, check

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIR = os.path.join(ROOT, "data", "models")
_lock = threading.Lock()


def _path(mid):
    if not re.fullmatch(r"m-[0-9]{8}-[0-9]{6}(-[0-9]+)?", str(mid)):
        raise ValueError("Unknown model.")
    return os.path.join(DIR, f"{mid}.json")


def model_sha(d):
    """The model's identity: its content without its id, name and dates."""
    body = {k: v for k, v in d.items() if k not in ("id", "name", "saved")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def save(d, name=None):
    """Store a model dictionary; returns its summary. The model is checked by building it first."""
    check(d)
    LinearModel(d)
    os.makedirs(DIR, exist_ok=True)
    with _lock:
        base = time.strftime("m-%Y%m%d-%H%M%S")
        mid, n = base, 1
        while os.path.exists(os.path.join(DIR, f"{mid}.json")):
            n += 1
            mid = f"{base}-{n}"
        d = dict(d, id=mid, name=(name or d.get("name") or mid).strip()[:120],
                 saved=time.strftime("%Y-%m-%dT%H:%M:%S"))
        with open(_path(mid), "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
    return summary(d)


def load(mid):
    try:
        with open(_path(mid), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise ValueError("That model is no longer saved.")


def delete(mid):
    p = _path(mid)
    if os.path.exists(p):
        os.remove(p)
    return {"ok": True}


def summary(d):
    src = d.get("source") or {}
    return {"id": d.get("id"), "name": d.get("name"), "saved": d.get("saved"), "Ts": d.get("Ts"),
            "inputs": [v["name"] for v in d.get("inputs", [])], "outputs": [v["name"] for v in d.get("outputs", [])],
            "library": src.get("library"), "structure": src.get("structure"), "fit_val": src.get("fit_val"),
            "kind": d.get("kind"), "states": (d.get("check") or {}).get("states"), "note": d.get("note")}


def listing():
    if not os.path.isdir(DIR):
        return []
    out = []
    for fn in sorted(os.listdir(DIR), reverse=True):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(DIR, fn), encoding="utf-8") as f:
                    out.append(summary(json.load(f)))
            except (OSError, ValueError):
                continue
    return out


def import_file(text, name=None):
    try:
        d = json.loads(text)
    except ValueError:
        raise ValueError("The file is not JSON.")
    if not isinstance(d, dict) or d.get("format") != FORMAT:
        raise ValueError("Not a model file from this tool.")
    return save(d, name or d.get("name"))
