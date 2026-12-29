"""Checks the Kalman filter: the libraries agree, it settles, removes offset, and holds an unstable process.

python tests/check_estimator.py [model files]"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from apc.control import estimator as E            # noqa: E402
from apc.control.lti import LinearModel           # noqa: E402
from apc.control.mpc import LinearMPC             # noqa: E402

bad = 0


def say(ok, text):
    global bad
    bad += not ok
    print("PASS " if ok else "FAIL ", text)


def tf(pairs, Ts, nu):
    return {"format": "apc-model/1", "Ts": Ts, "kind": "tf", "inputs": [{"name": f"u{j}"} for j in range(nu)],
            "outputs": [{"name": f"y{i}"} for i in range(len(pairs))], "u_op": [0.0] * nu, "y_op": [0.0] * len(pairs), "tf": pairs}


def settings(m, kind="input", meas=.05, proc=.1, drift=.05):
    n = {"input": len(m.inputs), "output": len(m.outputs), "none": 0}[kind]
    return {"disturbance": kind, "meas": [meas] * len(m.outputs), "proc": [proc] * len(m.inputs), "drift": [drift] * n}


def loop(d, est, steps=400, load=.3, noise=.02, x0=0.0):
    """The controller on the model with an unseen load on the inputs: the last quarter's largest distance from 0."""
    m, rng = LinearModel(d), np.random.default_rng(1)
    k = E.Kalman(m, est) if est else None
    mpc, nu, ny = LinearMPC(m), len(m.inputs), len(m.outputs)
    cfg = {"P": 30, "M": 8, "mvs": [dict(role="mv", auto=True, lo=-3, hi=3, dmax=None, wmove=.1, span=1)] * nu,
           "cvs": [dict(sp=0., wsp=1., tau=0., lo=None, hi=None, span=1)] * ny}
    xp, x, u = np.full(m.n, x0), np.zeros(m.n), np.zeros(nu)
    ys, y = [], m.output(xp, u)
    if k:
        k.start(y, u)
    for i in range(steps):
        y = m.output(xp, u + load) + rng.normal(0, noise, ny)
        ys.append(y)
        if np.abs(y).max() > 1e4:
            return np.inf
        if k:
            k.correct(y, u); x = k.x
        u = u + mpc.solve(x, u, y, cfg, k)["du"]
        k.predict(u) if k else None
        x = m.step(x, u)
        xp = m.step(xp, u + load)
    return np.abs(np.mean(ys[-steps // 4:], axis=0)).max()


Ts = .05
unstable = tf([[{"b": [0, .06, .06], "a": [1, -1.99, .97]}]], Ts, 1)
tank = tf([[{"b": [0, .1], "a": [1, -.9]}, {"b": [0, 0, 0, .05], "a": [1, -.95]}],
           [{"b": [0, .02], "a": [1, -.97]}, {"b": [0, .1], "a": [1, -.8]}]], 1.0, 2)
integ = tf([[{"b": [0, .1], "a": [1, -1]}]], 1.0, 1)
for name, d in (("unstable", unstable), ("2x2 stable", tank), ("integrating", integ)):
    m = LinearModel(d)
    for kind in ("input", "output"):
        if (name, kind) == ("integrating", "output"):
            try:
                E.design(d, {"settings": settings(m, kind)}); say(False, "integrating with an output offset should be refused")
            except ValueError as e:
                say(True, f"integrating, output offset refused: {e}")
            continue
        a = E.design(d, {"settings": settings(m, kind)})
        b = E.design(d, {"settings": settings(m, kind), "library": "control"})
        gap = np.abs(np.array(a["L"]) - np.array(b["L"])).max()
        say(gap < 1e-6, f"{name}, {kind}: SciPy and python-control gains differ by {gap:.1e}, settles in {a['check']['settle_s']:.2f} s")
        for st in ("fixed", "varying"):
            off = loop(d, dict(a, structure=st), x0=.05 if name == "unstable" else 0.)
            say(off < .05, f"{name}, {kind}, {st} gain: mean offset under a load {off:.3f}")
off = loop(unstable, None, x0=.05)
say(off == np.inf, "unstable without a filter runs away, as expected")
a = E.design(unstable, {"settings": settings(LinearModel(unstable))})
k = E.Kalman(LinearModel(unstable), dict(a, structure="varying")); k.start([0.], [0.])
for _ in range(500):
    k.correct([0.], [0.]); k.predict([0.])
say(np.abs(k.P - k.Pss).max() < 1e-6 * np.abs(k.Pss).max(), "varying gain settles at the fixed one")
for p in sys.argv[1:]:
    d = json.load(open(p, encoding="utf-8")); m = LinearModel(d)
    s = {"disturbance": "output", "meas": [max(abs(v) * .01, 1e-3) for v in m.y_op], "proc": [max(abs(v) * .02, 1e-3) for v in m.u_op],
         "drift": [max(abs(v) * .01, 1e-3) for v in m.y_op]}
    try:
        a = E.design(d, {"settings": s})
        say(True, f"{os.path.basename(p)}: {m.n} states, settles in {a['check']['settle_s']:.1f} s")
    except ValueError as e:
        say(False, f"{os.path.basename(p)}: {m.n} states: {e}")
print("All checks passed." if not bad else f"{bad} failed.")
sys.exit(bool(bad))
