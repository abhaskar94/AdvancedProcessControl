"""Live control: the controller on the real process, over the OPC UA link.

The same controller and tuning as Simulation testing. What changes:
  * each manipulated variable (MV) is tied to the process tag of its setpoint, each controlled variable (CV) and
    disturbance variable (DV) to the tag that measures it;
  * a CV may be smoothed before the controller sees it: a first-order filter with a time constant in seconds;
  * time is process time (the tags' source timestamps): one control interval each time the process moves on by the
    model's sample time, whatever the process speed. If the process moved on by several intervals, the model is
    advanced over all of them with the inputs held;
  * three modes: Off (nothing runs), Advisory (moves computed and shown, nothing written), Closed loop (the moves
    written to the MV tags). Closed loop is reached only from Advisory. A refused write or a lost connection drops
    the controller back to Advisory, so it never writes blind.
If the process has a ClientClosedLoop tag, it is set True while the loop is closed and False otherwise.
The signals and tuning of each model are saved in data/live/<model id>.json at every change, so a restart keeps them.
"""
import json
import math
import os
import re
import threading
import time

import numpy as np

from . import store
from .lti import LinearModel
from .mpc import LinearMPC
from .simulator import Sim, _r

MODES = ("off", "advisory", "closed")
KEEP = {"mvs": ("tag", "role", "auto", "lo", "hi", "dmax", "wmove"), "cvs": ("tag", "smooth", "sp", "wsp", "tau", "lo", "hi")}
POLL_S = 0.25


def _key(name):
    """A name reduced for matching: lower case, letters and digits only, units in brackets dropped."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\[.*?\]", "", str(name)).lower())


class Live(Sim):
    def __init__(self, link, model_d):
        self.link = link
        self.model_d = self.plant_d = model_d
        self.model = self.plant = LinearModel(model_d)
        self.pu = list(range(len(self.model.inputs)))
        self.py = list(range(len(self.model.outputs)))
        self.mpc = LinearMPC(self.model)
        self.lock = threading.RLock()
        self.running, self.speed, self.mode = False, 1, "off"
        self.thread, self.last = None, None
        self.cfg = self._defaults()
        for mv in self.cfg["mvs"]:
            mv["tag"] = None
        for cv in self.cfg["cvs"]:
            cv.update(tag=None, smooth=0.0)
        self.u = self.model.u_op.copy()
        self.y_now = self.model.y_op.copy()
        self.raw = [None] * len(self.model.outputs)
        self.h = {"k": [], "t": [], "y": [], "raw": [], "u": [], "advice": [], "sp": [], "cv_lo": [], "cv_hi": [],
                  "mv_lo": [], "mv_hi": []}
        self.k = self.k0 = 0
        self.t_proc = None             # process time of the latest reading
        self.pace = []                 # (process time, wall time) of recent readings, for the process speed
        self.proc_speed = None
        self.status = "Off."
        self.alert = None              # why the loop last opened by itself; kept until the mode is changed
        self.mapped_once = False
        self._restart()

    def _restart(self):
        """Forget the controller's state (it starts again from the next reading); keep the history and tuning."""
        self.x = None
        self.t_last = None             # process time of the last control interval
        self.t_seen = None
        self.filt = [None] * len(self.model.outputs)
        self.u_applied = None
        self.advice = None

    # ------------------------------------------------------------ tags
    def tags(self):
        with self.link.lock:
            return list(self.link.tags), dict(self.link.values), self.link.status

    def auto_map(self, tags):
        """Suggest a tag for each variable whose name matches one tag's name (letters and digits, units dropped)."""
        numeric = [t for t in tags if t["numeric"]]
        for grp, want_write in (("mvs", True), ("cvs", False)):
            for row in self.cfg[grp]:
                if row.get("tag"):
                    continue
                k = _key(row["name"])
                hits = [t for t in numeric if _key(t["name"]) and (k == _key(t["name"]) or k.startswith(_key(t["name"])))
                        and (t["writable"] or not want_write)]
                if len(hits) == 1:
                    row["tag"] = hits[0]["id"]
        self.mapped_once = True

    def missing(self, tags, closing=False):
        """What stops the controller from running: unmapped variables, unknown or (to close the loop) read-only tags."""
        byid = {t["id"]: t for t in tags}
        out = []
        for mv in self.cfg["mvs"]:
            t = byid.get(mv.get("tag"))
            if not mv.get("tag"):
                out.append(f"{mv['name']}: no tag")
            elif t is None:
                out.append(f"{mv['name']}: tag not on the server")
            elif closing and mv["role"] == "mv" and mv["auto"] and not t["writable"]:
                out.append(f"{mv['name']}: {t['name']} is read only")
        for cv in self.cfg["cvs"]:
            if not cv.get("tag"):
                out.append(f"{cv['name']}: no tag")
            elif cv["tag"] not in byid:
                out.append(f"{cv['name']}: tag not on the server")
        return out

    # ------------------------------------------------------------ the loop
    def _loop(self):
        while True:
            with self.lock:
                if not self.running:
                    return
            try:
                self._poll()
            except Exception as e:                                   # never let the thread die silently
                with self.lock:
                    self._drop(f"Controller error: {type(e).__name__}: {str(e)[:160]}")
            time.sleep(POLL_S)

    def _drop(self, why):
        """Back to Advisory (from Closed loop), with the reason."""
        if self.mode == "closed":
            self.mode = "advisory"
            self._flag(False)
            self.status = f"{why} Advisory: nothing written."
            self.alert = {"t": self.t_proc, "wall": time.time(), "why": why}
        else:
            self.status = why

    def _flag(self, closed):
        tag = next((t for t in self.link.tags if t["name"] == "ClientClosedLoop" and t["writable"]), None)
        if tag:
            try:
                self.link.write(tag["id"], closed)
            except Exception:
                pass

    def _poll(self):
        tags, values, status = self.tags()
        with self.lock:
            if status != "connected":
                self._drop("No connection to the process.")
                self._restart()
                return
            gaps = self.missing(tags)
            if gaps:
                self._drop("Not mapped: " + "; ".join(gaps) + ".")
                return
            ids = [mv["tag"] for mv in self.cfg["mvs"]] + [cv["tag"] for cv in self.cfg["cvs"]]
            bad = [i for i in ids if not (values.get(i) and values[i]["ok"] and isinstance(values[i]["v"], (int, float))
                                         and not isinstance(values[i]["v"], bool) and math.isfinite(values[i]["v"]))]
            if bad:
                names = {t["id"]: t["name"] for t in tags}
                self._drop("No good reading from " + ", ".join(names.get(i, i) for i in bad) + ".")
                return
            t = max(values[i]["ts"] for i in ids)
            if self.t_seen is not None and t <= self.t_seen:
                return                                               # nothing new
            # the CVs, smoothed on every new reading
            raw = np.array([float(values[cv["tag"]]["v"]) for cv in self.cfg["cvs"]])
            for c, cv in enumerate(self.cfg["cvs"]):
                tau = float(cv.get("smooth") or 0)
                if tau > 0 and self.filt[c] is not None and self.t_seen is not None:
                    a = 1.0 - math.exp(-max(t - self.t_seen, 0.0) / tau)
                    self.filt[c] += a * (raw[c] - self.filt[c])
                else:
                    self.filt[c] = float(raw[c])
            self.t_seen, self.t_proc = t, t
            now = time.time()
            self.pace = [(a, b) for a, b in self.pace if now - b < 30] + [(t, now)]
            if len(self.pace) > 2 and self.pace[-1][1] - self.pace[0][1] > 3:
                self.proc_speed = (self.pace[-1][0] - self.pace[0][0]) / (self.pace[-1][1] - self.pace[0][1])
            self.raw = [float(v) for v in raw]
            self.y_now = np.array(self.filt, dtype=float)
            u_meas = np.array([float(values[mv["tag"]]["v"]) for mv in self.cfg["mvs"]])
            Ts = self.model.Ts
            if self.t_last is None:                                   # first reading: start steady here
                n = 0
                self.x = self.model.steady_state(u_meas)
                for c, cv in enumerate(self.cfg["cvs"]):
                    if cv["sp"] is None:
                        cv["sp"] = _r(self.y_now[c])
                self.t_last = t
            else:
                n = int((t - self.t_last) / Ts + 1e-9)
                if n < 1:
                    self.u = u_meas if self.mode != "closed" else self.u
                    return
                for _ in range(min(n, 2000)):                         # the model over the intervals gone by
                    self.x = self.model.step(self.x, self.u_applied)
                self.t_last += n * Ts
            self._tick(u_meas, n, tags)

    def _tick(self, u_meas, n, tags):
        cfg, closed = self.cfg, self.mode == "closed"
        solve_cfg = dict(cfg, mvs=[dict(mv, auto=mv["role"] == "mv" and mv["auto"]) for mv in cfg["mvs"]])
        try:
            res = self.mpc.solve(self.x, u_meas, self.y_now, solve_cfg)
        except Exception as e:
            res = None
            self._drop(f"Controller error: {type(e).__name__}: {str(e)[:160]}")
        u_new = u_meas + (res["du"] if res is not None else 0)
        auto = [mv["role"] == "mv" and mv["auto"] for mv in cfg["mvs"]]
        self.advice = [float(v) for v in u_new]
        applied = u_meas.copy()
        if closed and res is not None:
            byid = {t["id"]: t for t in tags}
            try:
                for j, mv in enumerate(cfg["mvs"]):
                    if auto[j]:
                        self.link.write(mv["tag"], float(u_new[j]))
                        applied[j] = u_new[j]
                self.status = res["status"]
            except Exception as e:
                self._drop(f"Write refused: {e}")
        elif res is not None:
            self.status = res["status"]
        for j, mv in enumerate(cfg["mvs"]):
            mv["value"] = float(applied[j])
        self.u, self.u_applied = applied, applied.copy()
        h = self.h
        if n == 0 and h["k"] and h["t"][-1] is not None:              # a restart: place it in process time, break the lines
            gap = max(2, int(round((self.t_proc - h["t"][-1]) / self.model.Ts)))
            for key, v in h.items():
                v.append(h["k"][-1] + 1 if key == "k" else None if key == "t" else [None] * len(v[-1]))
            self.k = h["k"][-2] + gap
        else:
            self.k = self.k if n == 0 else self.k - 1 + n            # self.k was one past the last row
        self._record(self.y_now)
        h["t"].append(_r(self.t_proc, 3)); h["raw"].append([_r(v) for v in self.raw])
        h["advice"].append([_r(v) for v in self.advice])
        if res is not None:
            self.last = {"k": self.k, "pred": res["pred"], "ref": res["ref"], "plan": res["plan"], "ms": res["ms"],
                         "solver": res.get("solver"), "ok": res.get("ok", True), "bias": res["bias"]}
        self.k += 1

    # ------------------------------------------------------------ mode and settings
    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError("Mode is off, advisory or closed loop.")
        tags, _, status = self.tags()
        with self.lock:
            if mode == self.mode:
                return
            if mode != "off" and status != "connected":
                raise ValueError("Not connected to a process.")
            if mode == "closed":
                if self.mode != "advisory":
                    raise ValueError("Run in Advisory first, then close the loop.")
                gaps = self.missing(tags, closing=True)
                if gaps:
                    raise ValueError("Can't close the loop: " + "; ".join(gaps) + ".")
                if not any(mv["role"] == "mv" and mv["auto"] for mv in self.cfg["mvs"]):
                    raise ValueError("No MV in automatic: nothing to write.")
            elif mode == "advisory":
                gaps = self.missing(tags)
                if gaps:
                    raise ValueError("Map every variable to a tag first: " + "; ".join(gaps) + ".")
            was = self.mode
            self.mode = mode
            self.alert = None
            if mode == "off":
                self.running = False
                self.status = "Off."
                self._restart()
            elif not self.running:
                self.running = True
                self.status = "Advisory: waiting for a reading."
                self.thread = threading.Thread(target=self._loop, name="mpc-live", daemon=True)
                self.thread.start()
            if mode == "closed":
                self.status = "Closed loop: next move at the next interval."
        if mode == "closed" or was == "closed":
            self._flag(mode == "closed")

    def update(self, patch):
        patch = dict(patch)
        tags, _, _ = self.tags()
        byid = {t["id"]: t for t in tags}
        with self.lock:
            for key in ("mvs", "cvs"):
                rows = self.cfg[key]
                for idx, ch in list((patch.get(key) or {}).items()):
                    ch = dict(ch)
                    row = rows[int(idx)]
                    if "tag" in ch:
                        tag = ch.pop("tag") or None
                        if self.mode != "off" and tag != row.get("tag"):
                            raise ValueError("Switch the controller off to change its tags.")
                        if tag and tag not in byid:
                            raise ValueError("That tag is not on the server.")
                        if tag and not byid[tag]["numeric"]:
                            raise ValueError(f"{byid[tag]['name']} is not a number.")
                        row["tag"] = tag
                    if "smooth" in ch:
                        v = ch.pop("smooth")
                        try:
                            v = 0.0 if v in (None, "") else float(v)
                        except (TypeError, ValueError):
                            raise ValueError(f"{row['name']}: '{v}' is not a number.")
                        if not math.isfinite(v) or v < 0:
                            raise ValueError(f"{row['name']}: smoothing is zero or more seconds.")
                        row["smooth"] = v
                    ch.pop("value", None)                               # values come from the process
                    patch[key] = {**patch[key], idx: ch}
            patch.pop("mode", None)
            closing_auto = self.mode == "closed"
        super().update(patch)
        with self.lock:
            if closing_auto and not any(mv["role"] == "mv" and mv["auto"] for mv in self.cfg["mvs"]):
                self.mode = "advisory"
                self.status = "No MV in automatic. Advisory: nothing written."
        if closing_auto and self.mode != "closed":
            self._flag(False)
        save_cfg(self)
        return {"ok": True}

    def snapshot(self, since=None):
        s = super().snapshot(since)
        with self.lock:
            s.update(t=self.t_proc, raw=[_r(v) if v is not None else None for v in self.raw],
                     advice=self.advice, mode=self.mode, alert=self.alert,
                     proc_speed=None if self.proc_speed is None else round(self.proc_speed, 2), poll_s=self.link.poll_s)
            s["model"]["inputs"] = self.model.inputs
            s["model"]["outputs"] = self.model.outputs
        return s


# ---------------------------------------------------------------- saved signals and tuning
def _cfg_path(mid):
    store._path(mid)                                   # checks the id
    return os.path.join(os.path.dirname(store.DIR), "live", f"{mid}.json")


def save_cfg(live):
    with live.lock:
        c = live.cfg
        d = {"P": c["P"], "M": c["M"], **{g: [{"name": r["name"], **{k: r.get(k) for k in KEEP[g]}} for r in c[g]] for g in KEEP}}
    path = _cfg_path(live.model_d["id"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, path)


def restore_cfg(live):
    try:
        with open(_cfg_path(live.model_d["id"]), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return False
    c = live.cfg
    if isinstance(d.get("P"), int) and isinstance(d.get("M"), int) and 1 <= d["M"] <= d["P"] <= 1000:
        c["P"], c["M"] = d["P"], d["M"]
    for g in KEEP:
        saved = {r.get("name"): r for r in d.get(g) or [] if isinstance(r, dict)}
        for row in c[g]:
            r = saved.get(row["name"])
            if r:
                row.update({k: r[k] for k in KEEP[g] if k in r})
    return True


# ---------------------------------------------------------------- one controller for the page
_live = None
_llock = threading.Lock()


def load(link, model_id):
    global _live
    model_d = store.load(model_id)
    with _llock:
        old = _live
        if old is not None and old.mode != "off":
            raise ValueError("Switch the controller off before changing its model.")
        new = Live(link, model_d)
        if old is not None and old.model_d.get("id") == model_d.get("id"):
            new.cfg = old.cfg
        else:
            restore_cfg(new)
        tags, _, _ = new.tags()
        if tags:
            new.auto_map(tags)
        _live = new
    return new.snapshot()


def current():
    with _llock:
        if _live is None:
            raise ValueError("No model loaded.")
        return _live


def state(since=None):
    with _llock:
        live = _live
    if live is None:
        return {"loaded": False}
    if not live.mapped_once:
        tags, _, _ = live.tags()
        if tags:
            with live.lock:
                live.auto_map(tags)
            save_cfg(live)
    return {"loaded": True, **live.snapshot(since)}
