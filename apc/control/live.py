"""Live control: the controller on the real process, over the OPC UA link.

The same controller and tuning as Simulation testing. What changes:
  * each manipulated variable (MV) is tied to the process tag of its setpoint, each controlled variable (CV) and
    disturbance variable (DV) to the tag that measures it;
  * a CV may be smoothed before the controller sees it: a first-order filter with a time constant in seconds;
  * time is process time (the tags' source timestamps): one control interval each time the process moves on by the
    model's sample time, whatever the process speed, at the reading nearest to it. Each new reading wakes the
    controller, so it can move as often as the link reads (10 ms at the fastest). If the process moved on by several intervals, the model is
    advanced over all of them with the inputs held;
  * the controller's state comes from the Kalman filter chosen in Simulation testing, corrected at every control
    interval, or from the model alone. Without a filter the controller can't hold an unstable process;
  * three modes: Off (nothing runs), Advisory (moves computed and shown, nothing written), Closed loop (the moves
    written to the MV tags). Closed loop is reached only from Advisory. A refused write or a lost connection drops
    the controller back to Advisory, so it never writes blind.
If the process has a ClientClosedLoop tag, it is set True while the loop is closed and False otherwise.
The signals and tuning of each model are saved in data/live/<model id>.json at every change, so a restart keeps them.

Going live is a guided sequence (the go-live checklist): the tuning from Simulation testing (reviewed before it
overwrites anything), the process connected, the signals checked, a bumpless start, Advisory, then Closed loop.
Bumpless start: until the loop closes, each MV takes the value of its setpoint tag and, with tracking on, each CV
setpoint follows the measurement (kept within the CV's limits). When the loop closes the setpoints hold where they
were, so the controller starts from the process as it is.
"""
import json
import math
import os
import re
import threading
import time

import numpy as np

from . import estimator, store
from .lti import LinearModel
from .mpc import LinearMPC
from . import simulator
from .simulator import Sim, _clamp, _r

MODES = ("off", "advisory", "closed")
LIVE_ONLY = False                                   # set by run_apc.py --live-only: no Modeling, no Simulation testing
KEEP = {"mvs": ("tag", "role", "auto", "lo", "hi", "dmax", "wmove"), "cvs": ("tag", "smooth", "sp", "wsp", "tau", "lo", "hi")}
# The tuning brought in from Simulation testing: horizons (P, M) plus these. Not the tags, smoothing, setpoints, roles
# or automatic/manual, which belong to the process.
TUNE = {"mvs": ("lo", "hi", "dmax", "wmove"), "cvs": ("wsp", "tau", "lo", "hi")}
WAIT_S = 0.5                                        # without a new reading, look again after this long
LABELS = {"P": "Prediction horizon", "M": "Control horizon", "lo": "Low", "hi": "High", "dmax": "Max move",
          "wmove": "Move weight", "wsp": "SP weight", "tau": "Response (s)"}
GUIDE = ("tuning", "signals", "start")              # the steps the person confirms; the others are read from the state


def _good(v):
    return bool(v and v.get("ok") and isinstance(v.get("v"), (int, float)) and not isinstance(v.get("v"), bool)
                and math.isfinite(v["v"]))


def _key(name):
    """A name reduced for matching: lower case, letters and digits only, units in brackets dropped."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\[.*?\]", "", str(name)).lower())


class Live(Sim):
    CHECK_MV_VALUE = False                 # MV values come from the process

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
        self.est, self.est_d, self.stable = None, None, self.model.stable()
        self.cfg = self._defaults()
        for mv in self.cfg["mvs"]:
            mv["tag"] = None
        for cv in self.cfg["cvs"]:
            cv.update(tag=None, smooth=0.0)
        self.cfg["track"] = True                 # CV setpoints follow the measurements until the loop closes
        self.guide = dict.fromkeys(GUIDE, False)
        self.source = None                       # the controller file the settings came from: name, saved, sha256
        self.endpoint = ""                       # and the process it is for
        self.u = self.model.u_op.copy()
        self.y_now = self.model.y_op.copy()
        self.raw = [None] * len(self.model.outputs)
        self.h = {"k": [], "t": [], "y": [], "est": [], "raw": [], "u": [], "advice": [], "sp": [], "cv_lo": [], "cv_hi": [],
                  "mv_lo": [], "mv_hi": []}
        self.k = self.k0 = 0
        self.t_proc = None             # process time of the latest reading
        self.pace = []                 # (process time, wall time) of recent readings, for the process speed
        self.proc_speed = None
        self.react = []                # ms from the start of a control interval's work to its last write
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
        seq = -1
        while True:
            with self.lock:
                if not self.running:
                    return
            try:
                self._poll()
            except Exception as e:                                   # never let the thread die silently
                with self.lock:
                    self._drop(f"Controller error: {type(e).__name__}: {str(e)[:160]}")
            seq = self.link.wait_new(seq, WAIT_S)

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
            if not self.pace or now - self.pace[-1][1] >= 0.2:
                self.pace = [(a, b) for a, b in self.pace if now - b < 30] + [(t, now)]
            if len(self.pace) > 2 and self.pace[-1][1] - self.pace[0][1] > 3:
                self.proc_speed = (self.pace[-1][0] - self.pace[0][0]) / (self.pace[-1][1] - self.pace[0][1])
            self.raw = [float(v) for v in raw]
            self.y_now = np.array(self.filt, dtype=float)
            u_meas = np.array([float(values[mv["tag"]]["v"]) for mv in self.cfg["mvs"]])
            Ts = self.model.Ts
            self._track(self.y_now)
            if self.t_last is None:                                   # first reading: start steady here
                n = 0
                self.x = self.model.steady_state(u_meas)
                if self.est is not None:
                    self.est.start(self.y_now, u_meas)
                for c, cv in enumerate(self.cfg["cvs"]):
                    if cv["sp"] is None:               # start at the measurement, kept within the limits
                        cv["sp"] = _r(_clamp(float(self.y_now[c]), cv["lo"], cv["hi"]))
                self.t_last = t
            else:
                gap = self.link.poll_s * (self.proc_speed or 1.0) / Ts        # intervals between readings
                n = int((t - self.t_last) / Ts + min(0.5, 0.5 * gap) + 1e-9)   # the reading nearest to the interval
                if n < 1:
                    self.u = u_meas if self.mode != "closed" else self.u
                    return
                for _ in range(min(n, 2000)):                         # the model over the intervals gone by
                    if self.est is not None:
                        self.est.predict(self.u_applied)
                    else:
                        self.x = self.model.step(self.x, self.u_applied)
                self.t_last += n * Ts
                if self.est is not None:
                    self.est.correct(self.y_now, self.u_applied)
            self._tick(u_meas, n, tags)

    def _tick(self, u_meas, n, tags):
        cfg, closed, t0 = self.cfg, self.mode == "closed", time.perf_counter()
        solve_cfg = dict(cfg, mvs=[dict(mv, auto=mv["role"] == "mv" and mv["auto"]) for mv in cfg["mvs"]])
        try:
            est = self.est
            res = self.mpc.solve(self.x if est is None else est.x, u_meas, self.y_now if est is None else est.output(u_meas),
                                 solve_cfg, est)
        except Exception as e:
            res = None
            self._drop(f"Controller error: {type(e).__name__}: {str(e)[:160]}")
        u_new = u_meas + (res["du"] if res is not None else 0)
        for j, mv in enumerate(cfg["mvs"]):                           # the solver's rounding: 3.0000000001 is refused by a tag that ends at 3
            for lim in (mv["lo"], mv["hi"]):
                if lim is not None and abs(u_new[j] - lim) < 1e-6 * max(1.0, abs(lim)):
                    u_new[j] = lim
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
        self.react = self.react[-199:] + [1000 * (time.perf_counter() - t0)]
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

    # ------------------------------------------------------------ bumpless start
    def tracking(self):
        return bool(self.cfg.get("track", True)) and self.mode != "closed"

    def _track(self, y):
        """Until the loop closes: each CV setpoint follows its measurement, kept within the CV's limits."""
        if not self.tracking():
            return
        for c, cv in enumerate(self.cfg["cvs"]):
            if y[c] is not None and math.isfinite(y[c]):
                cv["sp"] = _r(_clamp(float(y[c]), cv["lo"], cv["hi"]))

    def track_idle(self, values):
        """With the controller off nothing polls: follow the process from the latest tag values."""
        with self.lock:
            if self.mode != "off":
                return
            for mv in self.cfg["mvs"]:
                v = values.get(mv.get("tag"))
                if _good(v):
                    mv["value"] = float(v["v"])
            self._track([float(values[cv["tag"]]["v"]) if _good(values.get(cv.get("tag"))) else None
                         for cv in self.cfg["cvs"]])

    def start_view(self, tags, values):
        """What the controller starts from: each MV's setpoint on the process, each CV's measurement and setpoint."""
        names = {t["id"]: t["name"] for t in tags}
        rows = []
        with self.lock:
            on = self.mode != "off" and self.t_seen is not None
            for j, mv in enumerate(self.cfg["mvs"]):
                v = values.get(mv.get("tag"))
                pv = float(v["v"]) if _good(v) else None
                note = ""
                if pv is None:
                    note = "No reading." if mv.get("tag") else "No tag."
                elif mv["role"] == "mv" and mv["auto"] and ((mv["lo"] is not None and pv < mv["lo"]) or (mv["hi"] is not None and pv > mv["hi"])):
                    note = "Outside its limits: the first moves bring it inside."
                rows.append({"g": "mvs", "i": j, "name": mv["name"], "kind": "DV" if mv["role"] == "dv" else "MV",
                             "tag": names.get(mv.get("tag"), mv.get("tag")), "process": _r(pv) if pv is not None else None,
                             "ctrl": _r(pv) if pv is not None else None, "note": note})
            for c, cv in enumerate(self.cfg["cvs"]):
                v = values.get(cv.get("tag"))
                pv = float(self.y_now[c]) if on else (float(v["v"]) if _good(v) else None)
                note = ""
                if pv is None:
                    note = "No reading." if cv.get("tag") else "No tag."
                elif cv["lo"] is not None and pv < cv["lo"]:
                    note = "Below its low limit" + (": the setpoint holds at the limit." if self.cfg.get("track", True) else ".")
                elif cv["hi"] is not None and pv > cv["hi"]:
                    note = "Above its high limit" + (": the setpoint holds at the limit." if self.cfg.get("track", True) else ".")
                rows.append({"g": "cvs", "i": c, "name": cv["name"], "kind": "CV", "tag": names.get(cv.get("tag"), cv.get("tag")),
                             "process": _r(pv) if pv is not None else None, "ctrl": cv["sp"], "note": note})
        return rows

    # ------------------------------------------------------------ the go-live checklist
    def checklist(self, tags, values, status):
        """Every step to Closed loop, in order, each done or not, with what is missing."""
        with self.lock:
            g, mode = self.guide, self.mode
            gaps = self.missing(tags, closing=True)
            remote = next((t for t in tags if t["name"] == "SetpointWritesAccepted"), None)
            if status != "connected":                    # which tags the server has is not known yet
                gaps = [x for x in gaps if not x.endswith("tag not on the server")]
            items = [
                {"id": "tuning", "done": g["tuning"], "label": "Tuning from the saved controller" if (self.source or {}).get("controller")
                 else "Tuning from the controller file" if self.source else
                 "Tuning checked" if LIVE_ONLY else "Tuning from Simulation testing",
                 "why": "" if g["tuning"] else "Not reviewed."},
                {"id": "connect", "done": status == "connected", "label": "Process connected",
                 "why": "" if status == "connected" else "Not connected."},
                {"id": "signals", "done": g["signals"] and not gaps, "label": "Signals mapped and checked",
                 "why": "; ".join(gaps) if gaps else "" if g["signals"] else "Not checked."},
                {"id": "start", "done": g["start"], "label": "Bumpless start",
                 "why": "" if g["start"] else "Start values not confirmed."},
            ]
            if remote is not None:
                rv = values.get(remote["id"])
                ok = bool(rv and rv.get("ok") and rv.get("v") is True)
                items.append({"id": "remote", "done": ok, "label": "Process accepts setpoint writes",
                              "why": "" if ok else "SetpointWritesAccepted is False: put the process in Remote."})
            items += [
                {"id": "advisory", "done": mode in ("advisory", "closed"), "label": "Advisory",
                 "why": "" if mode != "off" else "Controller off."},
                {"id": "closed", "done": mode == "closed", "label": "Closed loop", "why": ""},
            ]
        return items

    def confirm(self, step, ok=True):
        if step not in GUIDE:
            raise ValueError("Unknown step.")
        tags, values, status = self.tags()
        with self.lock:
            if ok and step == "signals":
                gaps = self.missing(tags, closing=True)
                if gaps:
                    raise ValueError("Not ready: " + "; ".join(gaps) + ".")
            if ok and step == "start":
                if not self.guide["signals"]:
                    raise ValueError("Check the signals first.")
                if status != "connected":
                    raise ValueError("Not connected to a process.")
                ids = [r.get("tag") for r in self.cfg["mvs"] + self.cfg["cvs"]]
                if not all(_good(values.get(i)) for i in ids):
                    raise ValueError("No good reading from every signal yet.")
            self.guide[step] = bool(ok)
            if not ok and step == "signals":
                self.guide["start"] = False
        return {"ok": True}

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
                _, values, _ = self.tags()
                todo = [i["label"] for i in self.checklist(tags, values, status)
                        if not i["done"] and i["id"] not in ("advisory", "closed")]
                if todo:
                    raise ValueError("Finish the checklist first: " + ", ".join(todo) + ".")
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

    def use_estimator(self, eid):
        with self.lock:
            if self.mode == "closed":
                raise ValueError("Switch to Advisory or Off to change the estimator.")
            super().use_estimator(eid)
            self._restart()                                   # starts again at the next reading

    def update(self, patch):
        patch = dict(patch)
        tags, _, _ = self.tags()
        byid = {t["id"]: t for t in tags}
        with self.lock:
            if "track" in patch:
                tr = bool(patch.pop("track"))
                if tr != bool(self.cfg.get("track", True)):
                    self.cfg["track"] = tr
                    self.guide["start"] = False
            tracking = self.tracking()
            for c, ch in (patch.get("cvs") or {}).items():
                if not tracking:
                    break
                if "sp" in ch:
                    raise ValueError("Setpoints follow the process until the loop closes. "
                                     "Turn off “Setpoints follow the process” to type one.")
                if "lo" in ch or "hi" in ch:                    # keep the followed setpoint inside the new limits
                    row = self.cfg["cvs"][int(c)]
                    lo, hi = ch.get("lo", row["lo"]), ch.get("hi", row["hi"])
                    try:
                        lo = None if lo in (None, "") else float(lo)
                        hi = None if hi in (None, "") else float(hi)
                    except (TypeError, ValueError):
                        continue
                    if row["sp"] is not None and (lo is None or hi is None or lo <= hi):
                        patch["cvs"] = {**patch["cvs"], c: {**ch, "sp": _r(_clamp(row["sp"], lo, hi))}}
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
                        if tag != row.get("tag"):
                            self.guide["signals"] = self.guide["start"] = False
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
                     proc_speed=None if self.proc_speed is None else round(self.proc_speed, 2), poll_s=self.link.poll_s,
                     react_ms=None if not self.react else round(sorted(self.react)[len(self.react) // 2], 2))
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
        d = {"P": c["P"], "M": c["M"], "est": c.get("est"), "track": bool(c.get("track", True)), "source": live.source, "endpoint": live.endpoint,
             **{g: [{"name": r["name"], **{k: r.get(k) for k in KEEP[g]}} for r in c[g]] for g in KEEP}}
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
    simulator._restore_est(live, d.get("est"))
    if isinstance(d.get("track"), bool):
        c["track"] = d["track"]
    live.source = d["source"] if isinstance(d.get("source"), dict) else None
    live.endpoint = d["endpoint"] if isinstance(d.get("endpoint"), str) else ""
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
        from_sim = False
        if old is not None and old.model_d.get("id") == model_d.get("id"):
            new.cfg = old.cfg
            simulator._restore_est(new, new.cfg.get("est"))
            new.guide = old.guide
            new.source, new.endpoint = old.source, old.endpoint
        elif not restore_cfg(new):                     # first time on the process: start from the tested tuning
            patch, info = sim_tuning(new)
            if patch is not None and info["same_model"]:
                new.update(patch)
                from_sim = True
        tags, _, _ = new.tags()
        if tags:
            new.auto_map(tags)
        _live = new
    try:
        with open(os.path.join(os.path.dirname(_cfg_path(model_d["id"])), "last.json"), "w", encoding="utf-8") as f:
            json.dump({"model": model_d["id"]}, f)
    except OSError:
        pass
    return {**new.snapshot(), "tuned_from_sim": from_sim}


def last_model():
    try:
        with open(os.path.join(os.path.dirname(store.DIR), "live", "last.json"), encoding="utf-8") as f:
            mid = json.load(f).get("model")
        store._path(mid)
        return mid
    except (OSError, ValueError, AttributeError):
        return None


def forget():
    """Let go of the open controller (it must be Off), so the next load reads its settings from disk."""
    global _live
    with _llock:
        if _live is not None and _live.mode != "off":
            raise ValueError("Switch the controller off first.")
        _live = None


def current():
    with _llock:
        if _live is None:
            raise ValueError("No model loaded.")
        return _live


def state(since=None):
    with _llock:
        live = _live
    if live is None:
        return {"loaded": False, "last": last_model()}
    if not live.mapped_once:
        tags, _, _ = live.tags()
        if tags:
            with live.lock:
                live.auto_map(tags)
            save_cfg(live)
    _, info = sim_tuning(live)
    tags, values, status = live.tags()
    live.track_idle(values)
    with live.lock:
        track = bool(live.cfg.get("track", True))
    return {"loaded": True, **live.snapshot(since), "sim_tuning": info, "track": track, "tracking": live.tracking(),
            "source": live.source, "endpoint": live.endpoint,
            "start": live.start_view(tags, values), "checklist": live.checklist(tags, values, status)}


def summary():
    """What the controller is doing, for the band on every page: mode, the tags it writes, why the loop last opened."""
    with _llock:
        live = _live
    if live is None:
        return {"loaded": False, "mode": "off"}
    tags, _, _ = live.tags()
    names = {t["id"]: t["name"] for t in tags}
    with live.lock:
        writes = [names.get(mv["tag"], mv["tag"]) for mv in live.cfg["mvs"] if mv["role"] == "mv" and mv["auto"] and mv.get("tag")]
        return {"loaded": True, "mode": live.mode, "writes": writes, "alert": live.alert}


# ---------------------------------------------------------------- tuning from Simulation testing
def sim_tuning(live):
    """Simulation testing's tuning as an update for this controller, matched by variable name.
    Returns (patch or None, info); info says which model it comes from and whether it already matches."""
    sc, name, sid, saved_at = _sim_source(live.model_d.get("id"))
    if sc is None:
        return None, {"ok": False, "why": "Simulation testing: no tuning for this model."}
    with live.lock:
        lc = live.cfg
        for g in TUNE:
            if sorted(r["name"] for r in sc[g]) != sorted(r["name"] for r in lc[g]):
                return None, {"ok": False, "why": "Simulation testing: a model with other variables."}
        patch, same = {"P": sc["P"], "M": sc["M"]}, sc["P"] == lc["P"] and sc["M"] == lc["M"]
        if sid == live.model_d.get("id") and (sc.get("est") is None or any(e["id"] == sc["est"] for e in estimator.listing(live.model_d))):
            patch["est"] = sc.get("est")                       # a filter belongs to its model: not copied from another one
            same = same and patch["est"] == lc.get("est")
        for g, keys in TUNE.items():
            src = {r["name"]: r for r in sc[g]}
            patch[g] = {}
            for i, row in enumerate(lc[g]):
                ch = {k: src[row["name"]].get(k) for k in keys}
                same = same and all(row.get(k) == v for k, v in ch.items())
                patch[g][str(i)] = ch
        info = {"ok": True, "from": name, "same_model": sid == live.model_d.get("id"), "matches": same, "saved": saved_at}
    return patch, info


def _sim_source(mid):
    """Simulation testing's tuning for a model: the open simulation if it has this model, else the tuning saved for
    it, else the open simulation of another model (matched by variable names later). (cfg, name, id, saved time)."""
    from . import simulator
    with simulator._slock:
        sim = simulator._sim
    if sim is not None and sim.model_d.get("id") == mid:
        with sim.lock:
            return ({"P": sim.cfg["P"], "M": sim.cfg["M"], "est": sim.cfg.get("est"), **{g: [dict(r) for r in sim.cfg[g]] for g in TUNE}},
                    sim.model_d.get("name"), mid, None)
    d = simulator.saved_tuning(mid)
    if d and all(isinstance(d.get(g), list) for g in TUNE):
        try:
            name = store.load(mid).get("name")
        except Exception:
            name = mid
        return {"P": d.get("P"), "M": d.get("M"), "est": d.get("est"), **{g: d[g] for g in TUNE}}, name, mid, d.get("saved")
    if sim is not None:
        with sim.lock:
            return ({"P": sim.cfg["P"], "M": sim.cfg["M"], "est": sim.cfg.get("est"), **{g: [dict(r) for r in sim.cfg[g]] for g in TUNE}},
                    sim.model_d.get("name"), sim.model_d.get("id"), None)
    return None, None, None, None


# ---------------------------------------------------------------- Transfer to process
def _changes(live, patch):
    """The settings the transfer would change: [{var, kind, field, now, new}], only those that differ."""
    out = []
    with live.lock:
        c = live.cfg
        for k in ("P", "M"):
            if patch.get(k) is not None and patch[k] != c[k]:
                out.append({"var": "Controller", "kind": "", "field": LABELS[k], "now": c[k], "new": patch[k]})
        if "est" in patch and patch["est"] != c.get("est"):
            names = {e["id"]: e["name"] for e in estimator.listing(live.model_d)}
            out.append({"var": "Controller", "kind": "", "field": "Estimator", "now": names.get(c.get("est")), "new": names.get(patch["est"])})
        for g, keys in TUNE.items():
            for i, ch in (patch.get(g) or {}).items():
                row = c[g][int(i)]
                kind = "CV" if g == "cvs" else "DV" if row["role"] == "dv" else "MV"
                for k in keys:
                    if k in ch and ch[k] != row.get(k):
                        out.append({"var": row["name"], "kind": kind, "field": LABELS[k], "now": row.get(k), "new": ch[k]})
    return out


def _target(link, model_id):
    """The controller the transfer goes to: the loaded one if it has this model, else a new one (not yet in use)."""
    model_d = store.load(model_id)
    with _llock:
        cur = _live
    if cur is not None and cur.model_d.get("id") == model_d.get("id"):
        return cur, True, os.path.exists(_cfg_path(model_d["id"]))
    if cur is not None and cur.mode != "off":
        raise ValueError(f"The controller is running {cur.model_d.get('name') or cur.model_d.get('id')} "
                         f"({'Closed loop' if cur.mode == 'closed' else 'Advisory'}). Switch it off before changing its model.")
    tmp = Live(link, model_d)
    return tmp, False, restore_cfg(tmp)


def transfer_review(link, model_id):
    """What Transfer to process would change, before it changes anything."""
    live, loaded, exists = _target(link, model_id)
    patch, info = sim_tuning(live)
    if patch is None:
        return {"ok": False, "why": info["why"]}
    if loaded and live.mode == "closed":
        return {"ok": False, "why": "Tuning is locked in Closed loop. Switch to Advisory to bring it in."}
    changes = _changes(live, patch)
    return {"ok": True, "model": model_id, "model_name": live.model_d.get("name"), "from": info["from"],
            "same_model": info["same_model"], "saved": info.get("saved"), "exists": exists or loaded,
            "loaded": loaded, "changes": changes}


def transfer(link, model_id, overwrite=True):
    """Open the model in Live control and, if asked, bring in Simulation testing's tuning. Marks the tuning step done."""
    live, loaded, _ = _target(link, model_id)
    if not loaded:
        load(link, model_id)
        live = current()
    if overwrite:
        if live.mode == "closed":
            raise ValueError("Tuning is locked in Closed loop. Switch to Advisory to bring it in.")
        patch, info = sim_tuning(live)
        if patch is None:
            raise ValueError(info["why"])
        n = len(_changes(live, patch))
        live.update(patch)
    else:
        n = 0
    with live.lock:
        live.guide["tuning"] = True
        live.guide["start"] = False if n else live.guide["start"]
        live.source = live.source if not overwrite or (live.source or {}).get("controller") else None    # a saved controller shows as changed
    save_cfg(live)
    return {"ok": True, "changed": n}


def from_sim():
    """Copy Simulation testing's tuning into the live controller (saved like any change)."""
    live = current()
    if live.mode == "closed":
        raise ValueError("Switch to Advisory or Off to bring in the tuning.")
    patch, info = sim_tuning(live)
    if patch is None:
        raise ValueError(info["why"])
    live.update(patch)
    with live.lock:
        live.guide["tuning"] = True
        live.guide["start"] = False
        live.source = live.source if (live.source or {}).get("controller") else None
    save_cfg(live)
    return {"ok": True, "from": info["from"]}
