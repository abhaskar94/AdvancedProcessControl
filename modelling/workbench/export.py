"""Turn a fitted model, from any library, into the library-neutral form a controller uses (apc.control.lti).

Every linear model becomes discrete transfer functions per input–output pair, or a state-space model, in
engineering units: the scaling used for fitting is folded into the coefficients. The result is then checked
against the library's own simulation over the fitted data, so a conversion mistake cannot go unnoticed.
Hammerstein models are nonlinear: they are linearised at the training mean, and the check says how close
the linear model comes.
"""
import math

import numpy as np

from apc.control.lti import FORMAT, LinearModel, fit_percent


def _lag(tau, Ts):
    a = math.exp(-Ts / max(float(tau), 1e-9))
    return np.array([0.0, 1.0 - a]), np.array([1.0, -a])


def _fopdt_pair(K, tau1, tau2, dead_s, Ts):
    b, a = _lag(tau1, Ts)
    if tau2 and tau2 > 0:
        b2, a2 = _lag(tau2, Ts)
        b, a = np.convolve(b, b2), np.convolve(a, a2)
    n = int(round(float(dead_s) / Ts))
    return np.concatenate((np.zeros(n), b * float(K))), a


def _tf(ex, ny, nu, Ts):
    """The library's export -> (kind, payload, linearised) with coefficients in the fitting (scaled) units."""
    form = ex.get("form")
    if form == "discrete transfer functions":                         # SIPPY input–output models
        return "tf", [[(np.asarray(ex["num_den"][i][j][0], float), np.asarray(ex["num_den"][i][j][1], float))
                       for j in range(nu)] for i in range(ny)], False
    if form == "discrete state space":                                # SIPPY subspace models
        return "ss", {k: np.atleast_2d(np.asarray(ex[k], float)) for k in "ABCD"}, False
    if form == "GEKKO ARX (scaled)":
        a, b = np.asarray(ex["a"], float), np.asarray(ex["b"], float)
        ur, yr = ex["u_range"], ex["y_range"]
        out = []
        for i in range(ny):
            den = np.concatenate(([1.0], -a[:, i])) if a.size else np.array([1.0])
            out.append([(np.concatenate(([0.0], b[i, :, j])) * yr[i] / ur[j], den) for j in range(nu)])
        return "tf", out, False
    if form == "first/second order plus dead time":
        K, T1, T2, dead = (np.asarray(ex[k], float) for k in ("K", "tau1", "tau2", "deadtime_s"))
        return "tf", [[_fopdt_pair(K[i, j], T1[i, j], T2[i, j], dead[i][j], Ts) for j in range(nu)]
                      for i in range(ny)], False
    if form == "Hammerstein":                                          # slope of each static curve at the training mean
        co, tau, span = np.asarray(ex["coeffs"], float), np.asarray(ex["tau"], float), ex["u_span"]
        return "tf", [[_fopdt_pair(co[i, j, 0] / span[j], tau[i, j], 0, ex["deadtime_s"][j], Ts) for j in range(nu)]
                      for i in range(ny)], True
    raise ValueError(f"No conversion for '{form}' models yet.")


def build(fit_export, sc, ins, outs, Ts, U, Y, itr, simulate):
    """fit_export: the library's export; sc: the Scaler used; U, Y: filtered data on the sample grid over every
    period; itr: training rows; simulate(U): the library's own model in engineering units.
    Returns the neutral model (without name and source) or {"error": ...}."""
    ny, nu = len(outs), len(ins)
    try:
        kind, body, linearised = _tf(fit_export or {}, ny, nu, Ts)
    except (KeyError, ValueError, IndexError, TypeError) as e:
        return {"error": f"Not convertible for control: {e}"}
    su, sy = np.asarray(sc.su, float), np.asarray(sc.sy, float)
    d = {"format": FORMAT, "Ts": Ts, "kind": kind,
         "inputs": [{"name": n} for n in ins], "outputs": [{"name": n} for n in outs],
         "u_op": [float(v) for v in U[0]], "y_op": [0.0] * ny}
    if kind == "tf":                                                   # fold the scaling into each pair's gain
        d["tf"] = [[{"b": (b * sy[i] / su[j]).tolist(), "a": a.tolist()} for j, (b, a) in enumerate(row)]
                   for i, row in enumerate(body)]
    else:
        A, B, C, D = body["A"], body["B"], body["C"], body["D"]
        d["ss"] = {"A": A.tolist(), "B": (B / su[None, :]).tolist(), "C": (C * sy[:, None]).tolist(),
                   "D": (D * sy[:, None] / su[None, :]).tolist()}
    try:
        m = LinearModel(d)
        dy = m.simulate(U, x0=np.zeros(m.n))                           # from rest at U[0], y_op = 0
    except Exception as e:                                             # a broken realisation: say so, keep the fit
        return {"error": f"Not convertible for control: {type(e).__name__}: {str(e)[:200]}"}
    ref = simulate(U)
    ref = ref - ref[0]
    span = np.maximum(np.ptp(Y, axis=0), 1e-12)
    err = float(np.nanmax(np.abs(dy - ref) / span)) if np.all(np.isfinite(dy)) else float("inf")
    # the operating point: the offset that best matches the training data, moved to the training mean
    y_op = np.mean(Y[itr] - dy[itr], axis=0)
    ubar = U[itr].mean(0)
    if m.stable():
        y_op = y_op + m.gains() @ (ubar - U[0])
        d["u_op"] = [float(v) for v in ubar]
    d["y_op"] = [float(v) for v in y_op]
    for k, n in enumerate(ins):
        d["inputs"][k].update(lo=float(U[:, k].min()), hi=float(U[:, k].max()))
    for k, n in enumerate(outs):
        d["outputs"][k].update(lo=float(Y[:, k].min()), hi=float(Y[:, k].max()))
    match = [fit_percent(ref[itr, i], dy[itr, i]) for i in range(ny)]
    d["check"] = {"states": m.n, "stable": m.stable(), "linearised": linearised,
                  "max_difference": err if math.isfinite(err) else None,
                  "match": [None if v is None else round(v, 3) for v in match]}
    if linearised:
        d["note"] = "Linearised at the training mean."
    elif not math.isfinite(err) or err > 1e-4:
        d["check"]["warning"] = "The converted model does not reproduce the fitted model."
    return d
