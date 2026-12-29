"""State estimation's page: build a Kalman filter for a saved model and test it before anything uses it.

Two tests. On recorded data (the data loaded in Modeling): from the state at each sample, how well are the outputs predicted
some steps ahead, with the filter and without it. On a simulated process: the controller runs the model with noise and a load
it does not see, with the filter and without it, and the filter's estimates are compared with what the simulation really did.
"""
import math
import threading
import time

import numpy as np

from . import estimator, store
from .lti import LinearModel
from .simulator import Sim, _r, _restore, _sig, saved_tuning

_lock = threading.Lock()
_built = None                 # the last filter built, not necessarily saved
MAX_SAMPLES = 4000


def _data(model):
    """Modeling's data for this model's variables at its sample time: (t, U, Y), or (None, why)."""
    try:
        from modelling.workbench import service
    except ImportError:
        return None, "Modeling is not part of this copy."
    try:
        got = service.resampled(model.inputs + model.outputs, model.Ts, MAX_SAMPLES)
    except ValueError as e:
        return None, str(e)
    if got is None:
        return None, "No data loaded in Modeling."
    name, t, X = got
    nu = len(model.inputs)
    return (t, X[:, :nu], X[:, nu:]), name or "Modeling data"


def _clean(v):
    return [[_r(x) for x in row] for row in np.atleast_2d(v)]


def options(mid):
    """The model and starting settings: noise from the data where there is some, else from the variables' ranges."""
    d = store.load(mid)
    m = LinearModel(d)
    dat, why = _data(m)
    span = lambda vs, op: [max((v.get("hi") or 0) - (v.get("lo") or 0), 0) or max(abs(o) * .2, 1.0) for v, o in zip(vs, op)]
    su, sy = span(d["inputs"], m.u_op), span(d["outputs"], m.y_op)
    meas, found = [_sig(.005 * s, 2) for s in sy], False
    if dat is not None:
        found = True
        for c in range(len(meas)):
            y = dat[2][:, c]
            dd = np.diff(y[np.isfinite(y)], 2)
            if len(dd) > 10:                     # noise is what changes from sample to sample: a robust second difference
                s = 1.4826 * float(np.median(np.abs(dd - np.median(dd)))) / math.sqrt(6)
                meas[c] = _sig(max(s, 1e-4 * sy[c]), 2)
    drift = [_sig(.01 * s, 2) for s in su]
    square = len(m.inputs) <= len(m.outputs)
    return {"model": store.summary(d), "sha": store.model_sha(d), "stable": m.stable(), "states": m.n, "libraries": estimator.LIBRARIES,
            "structures": estimator.STRUCTURES, "disturbances": estimator.DISTURBANCES,
            "data": why if dat is not None else None, "why": None if dat is not None else why,
            "noise_from_data": found,
            "defaults": {"disturbance": "input" if square else "output", "meas": meas, "proc": [_sig(.02 * s, 2) for s in su],
                         "drift": {"input": drift, "output": [_sig(.01 * s, 2) for s in sy]}}}


def _on_data(model, d, dat, ahead):
    t, U, Y = dat
    k, N, ny = estimator.Kalman(model, d), len(t), len(model.outputs)
    ok = np.isfinite(U).all(axis=1) & np.isfinite(Y).all(axis=1)
    if ok.sum() < ahead + 5:
        raise ValueError("Too few samples with every variable present.")
    first = int(np.argmax(ok))
    E = np.full((N, ny), np.nan)
    F = {n: np.full((N, ny), np.nan) for n in ("one", "with", "without")}      # one step ahead; `ahead` steps ahead
    x, u = model.steady_state(U[first]), U[first]
    k.start(Y[first], u)
    dist = np.full((N, len(k.on)), np.nan)

    def run(x0, i, add):
        z = np.array(x0)
        for q in range(ahead):
            z = model.step(z, U[i + q] + add)
        return z
    pad = np.zeros(len(model.inputs))
    for i in range(first, N):
        if not ok[i]:
            continue
        u = U[i]
        if i > first:
            F["one"][i] = k.output(U[i - 1])
            k.correct(Y[i], U[i - 1])
        E[i], dist[i] = k.output(u), k.dist
        if i + ahead < N and ok[i:i + ahead + 1].all():
            add, off = pad.copy(), np.zeros(ny)
            if k.s["disturbance"] == "input":
                add[k.on] = k.dist
            elif k.s["disturbance"] == "output":
                off[k.on] = k.dist
            uf = U[i + ahead - 1]
            F["with"][i + ahead] = model.output(run(k.x, i, add), uf + add) + off
            F["without"][i + ahead] = model.output(run(x, i, pad), uf) + Y[i] - model.output(x, u)
        k.predict(u)
        x = model.step(x, u)
    rows = []
    for c, name in enumerate(model.outputs):
        err = lambda key: None if not np.isfinite(F[key][:, c]).any() else _r(float(np.sqrt(np.nanmean((F[key][:, c] - Y[:, c]) ** 2))))
        rows.append({"name": name, "one": err("one"), "with": err("with"), "without": err("without")})
    return {"t": [_r(v, 3) for v in t - t[0]], "u": _clean(U.T), "y": _clean(Y.T), "est": _clean(E.T),
            "ahead": _clean(F["with"].T), "without": _clean(F["without"].T), "d": _clean(dist.T) if dist.size else [], "rows": rows}


def _on_sim(model_d, d, load, steps):
    """The controller on a simulated process, with the filter and without it. The load comes on a fifth of the way in."""
    out = {}
    saved = saved_tuning(model_d.get("id")) if model_d.get("id") else None
    for key in ("with", "without"):
        sim = Sim(model_d)
        if saved:
            _restore(sim, dict(saved, est=None))
        sim.mode = "closed"
        for mv in sim.cfg["mvs"]:
            mv["load"] = 0.0
        for c, cv in enumerate(sim.cfg["cvs"]):
            cv.update(gain=1.0, dist=0.0, noise=d["settings"]["meas"][c], sp=None)
        sim.reset()
        if key == "with":
            sim.est, sim.est_d = estimator.Kalman(sim.model, d), d
            sim.est.start(sim.y_now, sim.u)
        true, dist, on = [], [], steps // 5
        limit = [20 * cv["span"] + 1e-9 for cv in sim.cfg["cvs"]]
        lost = None
        for i in range(steps):
            if i == on:
                for j, mv in enumerate(sim.cfg["mvs"]):
                    mv["load"] = load[j]
            true.append(sim.plant.output(sim.xp, sim._plant_u(sim.u)))
            sim.tick()
            dist.append(sim.est.dist.copy() if sim.est else [])
            if any(abs(v - o) > s for v, o, s in zip(sim.y_now, sim.model.y_op, limit)):
                lost = _r((i - on) * sim.model.Ts, 3)
                break
        T, sp = np.array(true), np.array([np.nan if cv["sp"] is None else cv["sp"] for cv in sim.cfg["cvs"]], float)
        tail = T[-max(5, len(T) // 5):]
        out[key] = {"true": _clean(T.T), "y": _clean(np.array(sim.h["y"], float).T), "u": _clean(np.array(sim.h["u"], float).T),
                    "est": _clean(np.array(sim.h["est"], float).T) if key == "with" else None,
                    "d": _clean(np.array(dist, float).T) if key == "with" and len(dist[0]) else [], "lost": lost,
                    "end": [_r(v) for v in np.abs(np.nanmean(tail, axis=0) - sp)] if lost is None else None,
                    "sp": [_r(v) for v in sp]}
    a = out["with"]
    e = np.array(a["est"], float) - np.array(a["true"], float)
    n = np.array(a["y"], float) - np.array(a["true"], float)
    half = e.shape[1] // 2
    rows = [{"name": name, "est": _r(float(np.sqrt(np.nanmean(e[c, half:] ** 2)))), "noise": _r(float(np.sqrt(np.nanmean(n[c, half:] ** 2)))),
             "end_with": a["end"][c] if a["end"] else None, "end_without": out["without"]["end"][c] if out["without"]["end"] else None}
            for c, name in enumerate(LinearModel(model_d).outputs)]
    N = len(a["true"][0])
    names = LinearModel(model_d).inputs
    truth = [[_r(load[names.index(x)] if i >= on else 0.0) for i in range(N)] for x in estimator.Kalman(LinearModel(model_d), d).names()] \
        if d["settings"]["disturbance"] == "input" else None
    return {"Ts": float(model_d["Ts"]), "on": on, "load": [_r(v) for v in load], "tuned": bool(saved), "d_true": truth, "rows": rows, **out}


def build(req):
    """Design a filter and run both tests."""
    global _built
    t0 = time.perf_counter()
    d = store.load(req.get("model"))
    m = LinearModel(d)
    est = estimator.design(d, req)
    ahead = int(req.get("ahead") or 10)
    if not 1 <= ahead <= 500:
        raise ValueError("Predict 1 to 500 steps ahead.")
    load = req.get("load") or []
    if len(load) != len(m.inputs) or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in load):
        raise ValueError("The test load needs one number for each input.")
    dat, why = _data(m)
    k = estimator.Kalman(m, est)
    out = {"model": store.summary(d), "stable": m.stable(), "library": est["library"], "structure": est["structure"], "settings": est["settings"],
           "check": est["check"], "Ts": m.Ts, "ahead": ahead, "load": load, "dist_names": k.names(), "filter": k.describe(), "data": None, "data_why": None if dat is not None else why, "sim": None,
           "sim_why": None, "data_name": why if dat is not None else None}
    if dat is not None:
        try:
            out["data"] = _on_data(m, est, dat, ahead)
        except ValueError as e:
            out["data_why"] = str(e)
    try:
        slow = est["check"]["settle_s"] / m.Ts
        out["sim"] = _on_sim(d, est, load, int(min(500, max(200, 2 * slow))))
    except ValueError as e:
        out["sim_why"] = str(e)
    out["seconds"] = round(time.perf_counter() - t0, 2)
    with _lock:
        _built = {"est": est, "result": out, "saved": req.get("saved")}
    return out


def save(name):
    with _lock:
        b = _built
    if b is None:
        raise ValueError("Build a filter first.")
    s = estimator.save(dict(b["est"], test={"ahead": b["result"]["ahead"], "load": b["result"]["load"]}), name)
    b["saved"] = s["id"]
    return s


def state():
    with _lock:
        b = _built
    return {"models": store.listing(), "estimators": estimator.listing(), "result": b["result"] if b else None, "saved": b["saved"] if b else None}
