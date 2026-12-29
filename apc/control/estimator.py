"""Linear Kalman filters for the controller: design, save, run.

A filter belongs to one saved model (matched by the model's content, so it still fits after the model is copied to another
device). It corrects the model's state from every measurement, so the predictions start from where the process is:

    before the measurement:  x = A x + B (u - u_op) + Bd d,      d = d
    at the measurement:      [x, d] += L (measured - predicted output)

d is an estimated constant disturbance, on the inputs (a load the controller does not see) or on the outputs (an offset).
It is what brings the outputs to their setpoints without offset when the process differs from the model.

Settings, as standard deviations in engineering units per control interval: measurement noise (each output), process noise
(each input: how far the process may stray from the model, as if the input had moved) and drift (each disturbance: how fast it
may change). A drift of zero leaves that disturbance out.
"""
import hashlib
import json
import math
import os
import re
import threading
import time

import numpy as np
from scipy import sparse
from scipy.linalg import solve_discrete_are

from . import store
from .lti import LinearModel

FORMAT = "apc-estimator/1"
MAX_STATES = 400
LIBRARIES = [
    {"id": "scipy", "name": "SciPy", "structures": ["fixed", "varying"]},
    {"id": "control", "name": "python-control", "structures": ["fixed", "varying"]},
]
STRUCTURES = [
    {"id": "fixed", "name": "Linear Kalman filter, fixed gain",
     "about": "One gain, computed once from the noise settings. The usual choice."},
    {"id": "varying", "name": "Linear Kalman filter, varying gain",
     "about": "The gain starts high and settles, so a wrong start is corrected faster. More work at every move."},
]
DISTURBANCES = [["input", "On the inputs"], ["output", "On the outputs"], ["none", "None"]]


def _dense(A):
    return A.toarray() if sparse.issparse(A) else np.asarray(A, float)


def _std(v, name, what, zero=False):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: {what} needs a number.")
    if not math.isfinite(v) or v < 0 or (v == 0 and not zero):
        raise ValueError(f"{name}: {what} must be {'zero or more' if zero else 'above zero'}.")
    return v


def settings(model, s):
    """The settings checked and complete, in the model's order of variables."""
    kind = s.get("disturbance", "input")
    if kind not in ("input", "output", "none"):
        raise ValueError("The disturbance is on the inputs, on the outputs, or none.")
    names = {"input": model.inputs, "output": model.outputs, "none": []}[kind]
    out = {"disturbance": kind}
    for key, group, what, zero in (("meas", model.outputs, "measurement noise", False), ("proc", model.inputs, "process noise", True),
                                   ("drift", names, "drift", True)):
        vals = s.get(key) or []
        if len(vals) != len(group):
            raise ValueError(f"The {what} needs one value for each of: {', '.join(group)}.")
        out[key] = [_std(v, n, what, zero) for v, n in zip(vals, group)]
    return out


def augment(model, s):
    """The model with its disturbances as extra states: A, B, C, D, which variables they act on, and the noise covariances."""
    A, n, ny = _dense(model.A), model.n, len(model.outputs)
    on = [i for i, v in enumerate(s["drift"]) if v > 0]
    nd = len(on)
    if s["disturbance"] == "input":
        Bd, Cd = model.B[:, on], model.D[:, on]
    else:
        Bd, Cd = np.zeros((n, nd)), np.eye(ny)[:, on]
    Aa = np.block([[A, Bd], [np.zeros((nd, n)), np.eye(nd)]])
    Ba = np.vstack([model.B, np.zeros((nd, len(model.inputs)))])
    Ca = np.hstack([model.C, Cd])
    Q = np.zeros((n + nd, n + nd))
    Q[:n, :n] = model.B @ np.diag(np.square(s["proc"])) @ model.B.T
    Q[n:, n:] = np.diag([s["drift"][i] ** 2 for i in on])
    return Aa, Ba, Ca, on, Q, np.diag(np.square(s["meas"]))


def _seen(A, C):
    """Can every part of the state that does not fade by itself be worked out from the outputs?"""
    lam = np.linalg.eigvals(A)
    size = max(1.0, np.abs(A).max())
    C = C / max(np.abs(C).max(), 1e-300)
    for v in lam[np.abs(lam) >= 1 - 1e-7]:
        s = np.linalg.svd(np.vstack([A - v * np.eye(len(A)), C]), compute_uv=False)
        if s[-1] < 1e-9 * size:
            return False
    return True


def design(model_d, req):
    """A filter for a model, as the dictionary that is saved (without id and name)."""
    model = LinearModel(model_d)
    lib, structure = req.get("library", "scipy"), req.get("structure", "fixed")
    if lib not in [x["id"] for x in LIBRARIES] or structure not in [x["id"] for x in STRUCTURES]:
        raise ValueError("Unknown library or estimator.")
    if not model.n:
        raise ValueError("This model has no states (pure gains): nothing to estimate.")
    if model.n > MAX_STATES:
        raise ValueError(f"This model has {model.n} states. The filter takes up to {MAX_STATES}: use a longer sample time or a "
                         "state-space model.")
    s = settings(model, req.get("settings") or {})
    A, _, C, on, Q, R = augment(model, s)
    if len(on) > len(model.outputs):
        raise ValueError(f"{len(on)} disturbances but only {len(model.outputs)} measured output"
                         f"{'s' if len(model.outputs) > 1 else ''}. Set drift to 0 for {len(on) - len(model.outputs)} of them.")
    if not _seen(A, C):
        if on and _seen(_dense(model.A), model.C):
            raise ValueError("The outputs can't tell this disturbance from the process itself. "
                             + ("Put it on the inputs." if s["disturbance"] == "output" else "Set some of the drifts to 0, or put it on the outputs."))
        raise ValueError("Part of this model neither fades nor shows in the outputs, so no filter can follow it. "
                         "A state-space model (N4SID) of the same data usually avoids this.")
    try:
        if lib == "control":
            import control
            _, P, _ = control.dlqe(A, np.eye(len(A)), C, Q, R)
            P = np.asarray(P, float)
        else:
            P = solve_discrete_are(A.T, C.T, Q, R)
    except Exception as e:
        raise ValueError(f"No filter found for these settings ({str(e)[:120]}). Raise the process noise.")
    L = np.linalg.solve(C @ P @ C.T + R, C @ P).T
    poles = np.abs(np.linalg.eigvals(A - A @ L @ C))
    if not np.all(np.isfinite(L)) or poles.max() >= 1 - 1e-9:
        raise ValueError("The filter would not settle with these settings. Raise the process noise.")
    slow = float(poles.max())
    after = P - L @ C @ P
    return {"format": FORMAT, "type": "linear-kalman", "library": lib, "structure": structure, "settings": s,
            "model": model_d.get("id"), "model_name": model_d.get("name"), "model_sha256": store.model_sha(model_d),
            "Ts": model.Ts, "inputs": model.inputs, "outputs": model.outputs, "L": L.tolist(), "P": P.tolist(),
            "check": {"states": model.n, "disturbances": len(on), "settle_s": 0.0 if slow < 1e-6 else -3 * model.Ts / math.log(slow),
                      "output_std": np.sqrt(np.maximum(np.diag(C @ after @ C.T), 0)).tolist()}}


class Kalman:
    """A saved filter at work on its model."""

    def __init__(self, model, d):
        check(d)
        if d["inputs"] != model.inputs or d["outputs"] != model.outputs or abs(float(d["Ts"]) - model.Ts) > 1e-9 * model.Ts:
            raise ValueError("This filter was built for another model.")
        self.m, self.d = model, d
        self.s = settings(model, d["settings"])
        self.A, self.B, self.C, self.on, self.Q, self.R = augment(model, self.s)
        self.L, self.Pss = np.asarray(d["L"], float), np.asarray(d["P"], float)
        if self.L.shape != (len(self.A), len(model.outputs)) or self.Pss.shape != self.A.shape:
            raise ValueError("This filter does not match its model.")
        self.varying = d["structure"] == "varying"
        self.P = 25 * self.Pss
        self.xa = np.zeros(len(self.A))
        self.e, self.L_now = None, self.L                      # the last measured - expected, and the gain used on it

    @property
    def x(self):
        return self.xa[:self.m.n]

    @property
    def dist(self):
        return self.xa[self.m.n:]

    def names(self):
        g = self.m.inputs if self.s["disturbance"] == "input" else self.m.outputs
        return [g[i] for i in self.on]

    def start(self, y, u):
        """Begin at rest at the measured outputs, with the disturbances that explain them."""
        du = np.asarray(u, float) - self.m.u_op
        M = np.vstack([np.eye(len(self.A)) - self.A, self.C])
        rhs = np.concatenate([self.B @ du, np.asarray(y, float) - self.m.y_op - self.m.D @ du])
        self.xa = np.linalg.lstsq(M, rhs, rcond=None)[0]
        self.e = None
        self.P = 25 * self.Pss

    def output(self, u):
        return self.C @ self.xa + self.m.D @ (np.asarray(u, float) - self.m.u_op) + self.m.y_op

    def correct(self, y, u):
        """Take in the measurement made with inputs u applied; returns measured - predicted."""
        e = np.asarray(y, float) - self.output(u)
        if not np.all(np.isfinite(e)):
            return e
        L = self.L
        if self.varying:
            PC = self.P @ self.C.T
            L = np.linalg.solve(self.C @ PC + self.R, PC.T).T
            K = np.eye(len(self.A)) - L @ self.C
            self.P = K @ self.P @ K.T + L @ self.R @ L.T
        self.xa = self.xa + L @ e
        self.e, self.L_now = e, L
        return e

    def describe(self):
        """The filter with its numbers, as the screens show it: Q, R, the gain and the estimates now."""
        sig = lambda M: [[float(f"{v:.5g}") for v in row] for row in np.atleast_2d(M)]
        return {"names": [f"x{i + 1}" for i in range(self.m.n)] + [f"d: {n}" for n in self.names()],
                "outputs": self.m.outputs, "inputs": self.m.inputs, "Ts": self.m.Ts, "settings": self.s, "varying": self.varying,
                "Q": sig(self.Q), "R": sig(self.R), "L": sig(self.L_now), "x": sig(self.xa)[0],
                "e": None if self.e is None else sig(self.e)[0]}

    def predict(self, u):
        self.xa = self.A @ self.xa + self.B @ (np.asarray(u, float) - self.m.u_op)
        if self.varying:
            self.P = self.A @ self.P @ self.A.T + self.Q

    def ahead(self, S, P):
        """What the disturbances, held as they are, add to the outputs at k+1..k+P. S: the model's step response."""
        ny = len(self.m.outputs)
        if self.s["disturbance"] == "input":
            return S[1:P + 1][:, :, self.on] @ self.dist
        out = np.zeros(ny)
        out[self.on] = self.dist
        return np.tile(out, (P, 1))


# ---------------------------------------------------------------- saved filters: data/estimators/<id>.json
_lock = threading.Lock()
_cache = {"key": None, "all": []}


def _dir():
    return os.path.join(os.path.dirname(store.DIR), "estimators")


def _path(eid):
    if not re.fullmatch(r"e-[0-9]{8}-[0-9]{6}(-[0-9]+)?", str(eid)):
        raise ValueError("Unknown estimator.")
    return os.path.join(_dir(), f"{eid}.json")


def check(d):
    if not isinstance(d, dict) or d.get("format") != FORMAT:
        raise ValueError("Not an estimator file from this tool.")
    if not all(k in d for k in ("structure", "settings", "model_sha256", "Ts", "inputs", "outputs", "L", "P")):
        raise ValueError("The estimator file is incomplete.")


def sha(d):
    """The filter's identity: its content without its id, name, dates and the model's local id."""
    body = {k: v for k, v in d.items() if k not in ("id", "name", "saved", "model", "model_name", "check")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def save(d, name=None):
    check(d)
    os.makedirs(_dir(), exist_ok=True)
    with _lock:
        base = time.strftime("e-%Y%m%d-%H%M%S")
        eid, n = base, 1
        while os.path.exists(_path(eid)):
            n += 1
            eid = f"{base}-{n}"
        d = dict(d, id=eid, name=(name or d.get("name") or eid).strip()[:120], saved=time.strftime("%Y-%m-%dT%H:%M:%S"))
        with open(_path(eid) + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        os.replace(_path(eid) + ".tmp", _path(eid))
        _cache["key"] = None
    return summary(d)


def keep(d):
    """The id of this filter here, saving it if it is new (a filter that came inside a controller file)."""
    for e in listing():
        if e["sha"] == sha(d):
            return e["id"]
    return save(d, d.get("name"))["id"]


def load(eid):
    try:
        with open(_path(eid), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise ValueError("That estimator is no longer saved.")


def delete(eid):
    with _lock:
        if os.path.exists(_path(eid)):
            os.remove(_path(eid))
        _cache["key"] = None
    return {"ok": True}


def summary(d):
    return {"id": d.get("id"), "name": d.get("name"), "saved": d.get("saved"), "model": d.get("model"), "model_name": d.get("model_name"),
            "structure": d.get("structure"), "library": d.get("library"), "disturbance": d["settings"]["disturbance"],
            "model_sha256": d["model_sha256"], "sha": sha(d)}


def listing(model_d=None):
    """Saved filters, newest first; only those that fit a model if one is given. Read again only when the folder changes."""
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
                            out.append(summary(json.load(f)))
                    except (OSError, ValueError, KeyError, TypeError):
                        continue
            _cache.update(key=key, all=out)
        rows = list(_cache["all"])
    if model_d is None:
        return rows
    want = store.model_sha(model_d)
    return [r for r in rows if r["model_sha256"] == want]
