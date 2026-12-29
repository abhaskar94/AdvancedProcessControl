"""Offline closed-loop simulation: a controller on one saved model, a plant from the same or another model.

The controller's state comes from a saved Kalman filter (State estimation) or, without one, from the model alone.
The plant can differ from the controller's model on purpose: a gain factor per output, a step disturbance, a load on an
input that the controller does not see, measurement noise, or a different saved model altogether. One control interval per step, at the model's
sample time; the run goes at a chosen multiple of real time.
"""
import bisect
import json
import math
import os
import threading
import time

import numpy as np

from . import estimator, store
from .lti import LinearModel
from .mpc import LinearMPC

MAX_ROWS = 20000
SPEEDS = (1, 5, 20, 60, 0)              # times real time; 0 = as fast as the solver allows


def _span(lo, hi, fallback=1.0):
    s = (hi - lo) if (lo is not None and hi is not None) else 0
    return s if s > 1e-12 else fallback


def _sig(v, n=4):
    """Round to n significant figures, for default values that read well."""
    v = float(v)
    return float(f"{v:.{n}g}") if math.isfinite(v) and v != 0 else v


def _within(row, field, word, limit_changed):
    """Refuse a setpoint (or typed MV value) outside the row's low and high limits."""
    v, lo, hi = row.get(field), row.get("lo"), row.get("hi")
    if v is None:
        return
    for bad, side, lim in ((lo is not None and v < lo, "below the low limit", lo), (hi is not None and v > hi, "above the high limit", hi)):
        if bad:
            if limit_changed:
                raise ValueError(f"{row['name']}: the {word} {_r(v)} would be {side} {_r(lim)}. Move the {word} first.")
            raise ValueError(f"{row['name']}: {word} {_r(v)} is {side} {_r(lim)}.")


def _clamp(v, lo, hi):
    if lo is not None:
        v = max(v, lo)
    if hi is not None:
        v = min(v, hi)
    return v


def _r(v, n=6):
    v = float(v)
    return round(v, n) if math.isfinite(v) else None


class Sim:
    CHECK_MV_VALUE = True                  # typed MV values must sit within the MV's limits (Live control reads them instead)

    def __init__(self, model_d, plant_d=None):
        self.model_d, self.plant_d = model_d, plant_d or model_d
        self.model = LinearModel(model_d)
        self.plant = LinearModel(self.plant_d)
        missing = [n for n in self.model.inputs + self.model.outputs if n not in self.plant.inputs + self.plant.outputs]
        if missing:
            raise ValueError(f"The plant model has no {', '.join(missing)}.")
        self.pu = [self.plant.inputs.index(n) if n in self.plant.inputs else None for n in self.model.inputs]
        self.py = [self.plant.outputs.index(n) for n in self.model.outputs]
        self.mpc = LinearMPC(self.model)
        self.stable = self.model.stable()
        self.lock = threading.RLock()
        self.running, self.speed, self.mode = False, 20, "closed"
        self.thread, self.last = None, None
        self.est, self.est_d = None, None
        self.cfg = self._defaults()
        self.reset()

    # ------------------------------------------------------------ set-up
    def _defaults(self):
        m, d = self.model, self.model_d
        settle = m.settling_steps(0.95)
        P = int(min(300, max(10, math.ceil(1.2 * settle))))
        M = int(min(20, max(3, P // 4)))
        mvs = []
        for j, v in enumerate(d["inputs"]):
            lo, hi = v.get("lo"), v.get("hi")
            span = _span(lo, hi, max(abs(m.u_op[j]) * 0.2, 1.0))
            mvs.append({"name": v["name"], "role": "mv", "auto": True, "value": float(m.u_op[j]),
                        "lo": _sig(lo - 0.1 * span) if lo is not None else None,
                        "hi": _sig(hi + 0.1 * span) if hi is not None else None,
                        "dmax": _sig(0.1 * span, 3), "wmove": 1.0, "span": span, "load": 0.0})
        cvs = []
        for c, v in enumerate(d["outputs"]):
            lo, hi = v.get("lo"), v.get("hi")
            span = _span(lo, hi, max(abs(m.y_op[c]) * 0.2, 1.0))
            cvs.append({"name": v["name"], "sp": None, "wsp": 1.0, "tau": 0.0, "lo": None, "hi": None,
                        "span": span, "gain": 1.0, "dist": 0.0, "noise": 0.0})
        return {"P": P, "M": M, "settle_steps": settle, "mvs": mvs, "cvs": cvs, "est": None}

    # ------------------------------------------------------------ the estimator
    def use_estimator(self, eid):
        """Take the state from this saved Kalman filter; None: from the model alone. It starts at rest at the measurement."""
        d = estimator.load(eid) if eid else None
        if d is not None and d["model_sha256"] != store.model_sha(self.model_d):
            raise ValueError("That estimator was built for another model.")
        k = estimator.Kalman(self.model, d) if d is not None else None
        with self.lock:
            if k is not None:
                k.start(self.y_now, self.u)
            self.est, self.est_d, self.cfg["est"] = k, d, eid or None

    def _est_info(self):
        if self.est is None:
            return None
        return {"id": self.cfg["est"], "e": None if self.est.e is None else [_r(v) for v in self.est.e], "name": self.est_d.get("name"), "y": [_r(v) for v in self.est.output(self.u)],
                "kind": self.est.s["disturbance"], "d": [[n, _r(v)] for n, v in zip(self.est.names(), self.est.dist)]}

    def reset(self):
        """Back to the start: inputs at the model's operating point, steady, setpoints at the outputs there.
        Tuning, limits and the plant settings stay."""
        with self.lock:
            u0 = self.model.u_op.copy()
            for j, mv in enumerate(self.cfg["mvs"]):
                mv["value"] = float(u0[j])
            for cv in self.cfg["cvs"]:
                cv["sp"] = None
            self.u = u0.copy()
            self.x = self.model.steady_state(u0)
            self.xp = self.plant.steady_state(self._plant_u(u0, load=False))
            self.k = 0
            self.k0 = 0
            self.rng = np.random.default_rng(1)
            self.y_now = self._measure()
            for c, cv in enumerate(self.cfg["cvs"]):
                if cv["sp"] is None:                       # start at the output, kept within the limits
                    cv["sp"] = _r(_clamp(float(self.y_now[c]), cv["lo"], cv["hi"]))
            # row k: the outputs measured at k and the inputs applied from k on
            if self.est is not None:
                self.est.start(self.y_now, self.u)
            self.h = {"k": [], "y": [], "est": [], "u": [], "sp": [], "cv_lo": [], "cv_hi": [], "mv_lo": [], "mv_hi": []}
            self.last = None
            self.status = "Ready."

    def _plant_u(self, u, load=True):
        """The inputs as the plant feels them: with the loads the controller does not see."""
        pu = self.plant.u_op.copy()
        for j, idx in enumerate(self.pu):
            if idx is not None:
                pu[idx] = u[j] + (float(self.cfg["mvs"][j].get("load") or 0) if load else 0.0)
        return pu

    def _measure(self):
        """Plant outputs now (with the inputs applied over the last interval), with gain, disturbance and noise."""
        yp = self.plant.output(self.xp, self._plant_u(self.u))
        out = np.zeros(len(self.py))
        for c, idx in enumerate(self.py):
            cv = self.cfg["cvs"][c]
            dev = yp[idx] - self.plant.y_op[idx]
            noise = float(cv.get("noise") or 0)
            out[c] = self.plant.y_op[idx] + float(cv.get("gain", 1.0)) * dev + float(cv.get("dist") or 0) + \
                (self.rng.normal(0, noise) if noise > 0 else 0.0)
        return out

    def _record(self, y):
        h, f = self.h, lambda v: None if v is None else float(v)
        h["k"].append(self.k)
        h["est"].append([_r(v) for v in self.est.output(self.u)] if self.est is not None else [None] * len(y))
        h["y"].append([_r(v) for v in y]); h["u"].append([_r(v) for v in self.u])
        h["sp"].append([f(cv["sp"]) if (cv["wsp"] or 0) > 0 else None for cv in self.cfg["cvs"]])
        h["cv_lo"].append([f(cv["lo"]) for cv in self.cfg["cvs"]]); h["cv_hi"].append([f(cv["hi"]) for cv in self.cfg["cvs"]])
        h["mv_lo"].append([f(mv["lo"]) for mv in self.cfg["mvs"]]); h["mv_hi"].append([f(mv["hi"]) for mv in self.cfg["mvs"]])
        if len(h["k"]) > MAX_ROWS:
            cut = len(h["k"]) - MAX_ROWS
            for key in h:
                del h[key][:cut]
            self.k0 = h["k"][0]

    # ------------------------------------------------------------ one control interval
    def tick(self):
        with self.lock:
            y = self.y_now
            cfg, est = self.cfg, self.est
            if est is not None:                                      # measured with the inputs of the interval before
                est.correct(y, self.u)
                self.x, y_now = est.x, est.output(self.u)
            else:
                y_now = y
            u_last = self.u.copy()
            closed = self.mode == "closed"
            for j, mv in enumerate(cfg["mvs"]):                      # manual MVs and DVs take the value set
                if not (closed and mv["role"] == "mv" and mv["auto"]):
                    u_last[j] = float(mv["value"])
            solve_cfg = dict(cfg, mvs=[dict(mv, auto=closed and mv["auto"]) for mv in cfg["mvs"]])
            try:
                res = self.mpc.solve(self.x, u_last, y_now, solve_cfg, est)
                self.status = res["status"] if closed else "Open loop: inputs as set."
            except Exception as e:                                   # keep the plant running, hold the MVs
                res = None
                self.status = f"Controller error: {type(e).__name__}: {str(e)[:160]}"
            u_new = u_last + (res["du"] if res is not None else 0)
            for j, mv in enumerate(cfg["mvs"]):
                if closed and mv["role"] == "mv" and mv["auto"]:
                    mv["value"] = float(u_new[j])
            self.u = u_new
            self._record(y)
            if res is not None:
                self.last = {"k": self.k, "pred": res["pred"], "ref": res["ref"], "plan": res["plan"],
                             "ms": res["ms"], "solver": res.get("solver"), "ok": res.get("ok", True),
                             "bias": res["bias"]}
            # the plant and the controller's model both move one interval with the new inputs
            self.xp = self.plant.step(self.xp, self._plant_u(self.u))
            if est is not None:
                est.predict(self.u)
                self.x = est.x
            else:
                self.x = self.model.step(self.x, self.u)
            self.k += 1
            self.y_now = self._measure()

    # ------------------------------------------------------------ run control
    def _loop(self):
        while True:
            with self.lock:
                if not self.running:
                    return
                speed = self.speed
            t0 = time.perf_counter()
            self.tick()
            if time.time() - getattr(self, "_run_saved", 0) > 30 and self is _sim:   # the run on disk every 30 s
                self._run_saved = time.time()
                try:
                    save_run(self)
                except OSError:
                    pass
            wait = (self.model.Ts / speed - (time.perf_counter() - t0)) if speed else 0.0
            time.sleep(max(wait, 0.002))

    def control(self, action, speed=None, mode=None):
        with self.lock:
            if speed is not None:
                if float(speed) not in SPEEDS:
                    raise ValueError("Unknown speed.")
                self.speed = float(speed)
            if mode is not None:
                if mode not in ("open", "closed"):
                    raise ValueError("Mode must be open or closed loop.")
                self.mode = mode
            if action == "run" and not self.running:
                self.running = True
                self.thread = threading.Thread(target=self._loop, name="mpc-sim", daemon=True)
                self.thread.start()
            elif action == "pause":
                self.running = False
            elif action == "step":
                self.running = False
            elif action == "reset":
                self.running = False
        if action == "step":
            self.tick()
        if action == "reset":
            if self.thread:
                self.thread.join(timeout=2)
            self.reset()

    def update(self, patch):
        """Change settings while running: P, M, and fields of mvs[j] / cvs[c].
        All or nothing: the change is checked on a copy and applied only if every part is allowed.
        A CV setpoint must sit within that CV's low and high limits, and a typed MV value within the MV's."""
        num = {"value", "lo", "hi", "dmax", "wmove", "sp", "wsp", "tau", "gain", "dist", "noise", "load"}
        if "est" in patch and (patch["est"] or None) != self.cfg.get("est"):
            self.use_estimator(patch["est"])
        with self.lock:
            live_cfg = self.cfg
            cfg = {**live_cfg, "mvs": [dict(r) for r in live_cfg["mvs"]], "cvs": [dict(r) for r in live_cfg["cvs"]]}
            if "P" in patch or "M" in patch:
                P = int(patch.get("P", cfg["P"])); M = int(patch.get("M", cfg["M"]))
                if not (1 <= M <= P <= 1000):
                    raise ValueError("Use 1 ≤ control horizon ≤ prediction horizon ≤ 1000.")
                if M > 60:
                    raise ValueError("Use a control horizon of 60 moves or fewer.")
                cfg["P"], cfg["M"] = P, M
            for key, rows in (("mvs", cfg["mvs"]), ("cvs", cfg["cvs"])):
                for idx, ch in (patch.get(key) or {}).items():
                    row = rows[int(idx)]
                    for f, v in ch.items():
                        if f in num:
                            if v in (None, ""):
                                if f in ("lo", "hi", "dmax", "sp"):
                                    row[f] = None
                                    continue
                                raise ValueError(f"{row['name']}: a value is needed.")
                            try:
                                v = float(v)
                            except (TypeError, ValueError):
                                raise ValueError(f"{row['name']}: '{v}' is not a number.")
                            if not math.isfinite(v):
                                raise ValueError(f"{row['name']}: '{v}' is not a number.")
                            if f in ("wmove", "wsp", "tau", "noise", "dmax") and v < 0:
                                raise ValueError(f"{row['name']}: use zero or more.")
                            if f == "gain" and v == 0:
                                raise ValueError(f"{row['name']}: a plant gain factor of zero removes the process.")
                            row[f] = v
                        elif f == "role" and key == "mvs":
                            if v not in ("mv", "dv"):
                                raise ValueError("Role must be MV or DV.")
                            row["role"] = v
                        elif f == "auto" and key == "mvs":
                            if bool(v) and not row["auto"]:
                                pass
                            if not bool(v):                     # to manual: hold where it is (bumpless)
                                row["value"] = float(self.u[int(idx)])
                            row["auto"] = bool(v)
                    lo, hi = row.get("lo"), row.get("hi")
                    if lo is not None and hi is not None and lo > hi:
                        raise ValueError(f"{row['name']}: the low limit is above the high limit.")
                    if key == "cvs" and ({"sp", "lo", "hi"} & set(ch)):
                        _within(row, "sp", "setpoint", "sp" not in ch)
                    if key == "mvs" and self.CHECK_MV_VALUE and row["role"] == "mv" and (
                            "value" in ch or ({"lo", "hi"} & set(ch) and (not row["auto"] or self.mode == "open"))):
                        _within(row, "value", "value", "value" not in ch)
            for key in ("mvs", "cvs"):                          # every part is allowed: apply it
                for old, new in zip(live_cfg[key], cfg[key]):
                    old.update(new)
            live_cfg["P"], live_cfg["M"] = cfg["P"], cfg["M"]
            cfg = live_cfg
            if patch.get("mode") in ("open", "closed") and patch["mode"] != self.mode:
                if patch["mode"] == "open":
                    for j, mv in enumerate(cfg["mvs"]):
                        mv["value"] = float(self.u[j])
                self.mode = patch["mode"]
        return {"ok": True}

    # ------------------------------------------------------------ what the page shows
    def snapshot(self, since=None):
        with self.lock:
            h = self.h
            i0 = 0 if since is None else bisect.bisect_right(h["k"], int(since))      # moves can be skipped: not k - k0
            rows = {k: v[i0:] for k, v in h.items()}
            last = self.last
            pred = None
            if last is not None and last["k"] == self.k - 1:
                P = len(last["pred"])
                pred = {"k": list(range(self.k, self.k + P)),
                        "y": [[_r(v) for v in col] for col in np.asarray(last["pred"]).T],
                        "ref": [[_r(v) for v in col] for col in np.asarray(last["ref"]).T],
                        "plan": [[_r(v) for v in col] for col in np.asarray(last["plan"]).T]}
            cfg = {**self.cfg, "mvs": [dict(mv) for mv in self.cfg["mvs"]], "cvs": [dict(cv) for cv in self.cfg["cvs"]]}
            return {"k": self.k, "k0": self.k0, "Ts": self.model.Ts,
                    "now": {"y": [_r(v) for v in self.y_now], "u": [_r(v) for v in self.u]},
                    "op": {"u": [_r(v) for v in self.model.u_op], "y": [_r(v) for v in self.model.y_op]}, "running": self.running, "speed": self.speed,
                    "mode": self.mode, "status": self.status, "config": cfg, "rows": rows, "pred": pred,
                    "solve": None if last is None else {"ms": round(last["ms"], 1), "solver": last["solver"],
                                                        "ok": last["ok"], "bias": [_r(v) for v in last["bias"]]},
                    "model": {"id": self.model_d.get("id"), "name": self.model_d.get("name"), "states": self.model.n,
                              "stable": self.stable},
                    "est": self._est_info(), "estimators": [{"id": e["id"], "name": e["name"]} for e in estimator.listing(self.model_d)],
                    "plant": {"id": self.plant_d.get("id"), "name": self.plant_d.get("name")}}

    def step_responses(self, horizon_steps=None):
        m = self.model
        N = int(horizon_steps or min(2000, max(20, int(1.5 * self.cfg["settle_steps"]) + 5)))
        S = m.step_response(N)
        G = m.gains()
        return {"Ts": m.Ts, "n": N, "inputs": m.inputs, "outputs": m.outputs,
                "s": [[[_r(v) for v in S[:, i, j]] for j in range(len(m.inputs))] for i in range(len(m.outputs))],
                "gains": [[_r(v) for v in row] for row in G], "stable": m.stable()}


# ---------------------------------------------------------------- saved tuning (survives a restart)
# data/sim/<model id>.json: the horizons, every MV and CV setting, the setpoints, the plant settings, the loop mode
# and the plant model; written at every change, read when the model is opened again. data/sim/last.json names the
# model last open, so the page reopens it after a restart.
SIM_KEEP = {"mvs": ("role", "auto", "value", "lo", "hi", "dmax", "wmove", "load"),
            "cvs": ("sp", "wsp", "tau", "lo", "hi", "gain", "dist", "noise")}


def _tune_dir():
    return os.path.join(os.path.dirname(store.DIR), "sim")


def _tune_path(mid):
    store._path(mid)                                   # checks the id
    return os.path.join(_tune_dir(), f"{mid}.json")


def _write_json(path, d):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, path)


def save_tuning(sim):
    with sim.lock:
        c = sim.cfg
        d = {"model": sim.model_d.get("id"), "plant": sim.plant_d.get("id"), "mode": sim.mode, "speed": sim.speed,
             "P": c["P"], "M": c["M"], "est": c.get("est"),
             "saved": time.strftime("%Y-%m-%dT%H:%M:%S"),
             **{g: [{"name": r["name"], **{k: r.get(k) for k in SIM_KEEP[g]}} for r in c[g]] for g in SIM_KEEP}}
    _write_json(_tune_path(d["model"]), d)
    _write_json(os.path.join(_tune_dir(), "last.json"), {"model": d["model"]})


def saved_tuning(mid):
    """The saved Simulation testing settings of a model, or None."""
    try:
        with open(_tune_path(mid), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _restore_est(sim, eid):
    """The estimator used last time, if it is still saved and still fits."""
    try:
        sim.use_estimator(eid)
    except ValueError:
        sim.use_estimator(None)


def _restore(sim, d):
    c = sim.cfg
    if isinstance(d.get("P"), int) and isinstance(d.get("M"), int) and 1 <= d["M"] <= d["P"] <= 1000 and d["M"] <= 60:
        c["P"], c["M"] = d["P"], d["M"]
    for g in SIM_KEEP:
        saved = {r.get("name"): r for r in d.get(g) or [] if isinstance(r, dict)}
        for row in c[g]:
            r = saved.get(row["name"])
            if r:
                row.update({k: r[k] for k in SIM_KEEP[g] if k in r})
    _restore_est(sim, d.get("est"))
    if d.get("mode") in ("open", "closed"):
        sim.mode = d["mode"]
    if d.get("speed") in SPEEDS:
        sim.speed = float(d["speed"])
    for j, mv in enumerate(c["mvs"]):                 # the run starts again: an MV the controller moves starts where the run does
        if mv["role"] == "mv" and mv["auto"] and sim.mode == "closed":
            mv["value"] = float(sim.u[j])


def save_run(sim):
    """The run so far (trends and the model and plant states), so a restart carries on from where it was."""
    with sim.lock:
        d = {"model": sim.model_d.get("id"), "plant": sim.plant_d.get("id"), "saved": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "k": sim.k, "k0": sim.k0, "x": [float(v) for v in sim.x], "xp": [float(v) for v in sim.xp],
             "est": sim.cfg.get("est"), "xa": None if sim.est is None else [float(v) for v in sim.est.xa],
             "u": [float(v) for v in sim.u], "h": sim.h}
        text = json.dumps(d)
    path = os.path.join(_tune_dir(), f"{d['model']}.run.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def _restore_run(sim):
    try:
        store._path(sim.model_d.get("id"))
        with open(os.path.join(_tune_dir(), f"{sim.model_d['id']}.run.json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return False
    if d.get("model") != sim.model_d.get("id") or d.get("plant") != sim.plant_d.get("id"):
        return False
    if len(d.get("x") or []) != sim.model.n or len(d.get("xp") or []) != sim.plant.n or len(d.get("u") or []) != len(sim.u):
        return False
    with sim.lock:
        sim.x, sim.xp, sim.u = np.array(d["x"], float), np.array(d["xp"], float), np.array(d["u"], float)
        sim.k, sim.k0 = int(d["k"]), int(d.get("k0", 0))
        sim.h = {key: list(d["h"].get(key) or []) for key in sim.h}
        if len(sim.h["est"]) != len(sim.h["k"]):                      # a run saved before there were estimators
            sim.h["est"] = [[None] * len(sim.model.outputs) for _ in sim.h["k"]]
        for j, mv in enumerate(sim.cfg["mvs"]):
            if mv["role"] == "mv" and mv["auto"]:
                mv["value"] = float(sim.u[j])
        sim.y_now = sim._measure()
        if sim.est is not None:
            if d.get("est") == sim.cfg["est"] and len(d.get("xa") or []) == len(sim.est.xa):
                sim.est.xa = np.array(d["xa"], float)
            else:
                sim.est.start(sim.y_now, sim.u)
        sim.status = f"Restored: the run as it was at {str(d.get('saved', ''))[11:16]}."
    return True


def last_model():
    try:
        with open(os.path.join(_tune_dir(), "last.json"), encoding="utf-8") as f:
            mid = json.load(f).get("model")
        store._path(mid)
        return mid
    except (OSError, ValueError, AttributeError):
        return None


# ---------------------------------------------------------------- one simulation for the page
_sim = None
_slock = threading.Lock()


def load(model_id, plant_id=None):
    global _sim
    model_d = store.load(model_id)
    saved = None
    if plant_id is None:                                            # opened again: the plant it was tested against
        saved = saved_tuning(model_d.get("id"))
        pid = (saved or {}).get("plant")
        if pid and pid != model_id:
            try:
                store.load(pid)
                plant_id = pid
            except Exception:
                pass
    plant_d = store.load(plant_id) if plant_id and plant_id != model_id else None
    sim = Sim(model_d, plant_d)
    with _slock:
        old = _sim
        if old is not None:
            old.control("pause")
        if old is not None and old.model_d.get("id") == model_d.get("id"):   # same model, other plant: keep the tuning
            with old.lock:
                sim.cfg["P"], sim.cfg["M"] = old.cfg["P"], old.cfg["M"]
                _restore_est(sim, old.cfg.get("est"))
                for grp, keys in (("mvs", ("role", "auto", "lo", "hi", "dmax", "wmove", "load")),
                                  ("cvs", ("wsp", "tau", "lo", "hi", "gain", "noise"))):
                    for a, b in zip(sim.cfg[grp], old.cfg[grp]):
                        a.update({k: b[k] for k in keys})
                sim.mode = old.mode
            sim.reset()
        else:
            saved = saved if saved is not None else saved_tuning(model_d.get("id"))
            if saved:
                with sim.lock:
                    _restore(sim, saved)
                _restore_run(sim)
        _sim = sim
    save_tuning(sim)
    return sim.snapshot()


def update(patch):
    sim = current()
    out = sim.update(patch)
    save_tuning(sim)
    return out


def control(action, speed=None, mode=None):
    sim = current()
    sim.control(action, speed, mode)
    if mode is not None or action == "reset":
        save_tuning(sim)
    if action in ("pause", "step", "reset"):
        save_run(sim)
    if speed is not None:
        save_tuning(sim)


def current():
    with _slock:
        if _sim is None:
            raise ValueError("No model loaded.")
        return _sim


def filter_now(sim, y, u):
    """The Kalman filter at work in a controller, with its numbers now."""
    if sim is None or sim.est is None:
        raise ValueError("No Kalman filter in use.")
    with sim.lock:
        return {"name": sim.est_d.get("name"), "k": sim.k, "y": [_r(v) for v in y], "expected": [_r(v) for v in sim.est.output(u)],
                **sim.est.describe()}


def state(since=None):
    with _slock:
        if _sim is None:
            return {"loaded": False, "last": last_model()}
    return {"loaded": True, **_sim.snapshot(since)}
