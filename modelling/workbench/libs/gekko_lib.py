"""GEKKO (Brigham Young University, APMonitor): optimisation suite with built-in identification and
dynamic estimation. Always solved on this PC (remote=False): by default GEKKO sends the model and data
to a public server."""
import numpy as np

from .base import P, FitError, delay, fmt, ls_gains, per_input, sim_fopdt

LIB = {"id": "gekko", "name": "GEKKO", "package": "gekko", "by": "Brigham Young University (APMonitor)",
       "about": "An equation-based optimisation suite for simulation, estimation and control. It has a "
                "built-in ARX identifier and fits any model you write as equations with moving horizon "
                "estimation (IMODE 5). Solved locally with IPOPT or APOPT.",
       "structures": []}


# ---------------------------------------------------------------- ARX through m.sysid
def _fit_arx(ctx):
    from gekko import GEKKO
    p, U, Y, Ts = ctx["params"], ctx["U"].copy(), ctx["Y"].copy(), ctx["Ts"]
    na, nb, nk = int(p["na"]), int(p["nb"]), int(p["nk"])
    scale, shift, pred = bool(p["scale"]), p["shift"], p["pred"]
    if pred == "model" and len(U) > 1500:
        raise FitError(f"Output-error fitting with {len(U)} samples is slow in GEKKO. Use a longer sample interval "
                       "(fewer than 1500 samples) or 'One step ahead'.")
    ctx["log"](f"GEKKO m.sysid(na={na}, nb={nb}, nk={nk}, shift='{shift}', scale={scale}, pred='{pred}', "
               f"objf={p['objf']}), solved locally")
    m = GEKKO(remote=False)
    t = np.arange(len(U)) * Ts
    _, prm, _ = m.sysid(t, U, Y, na=na, nb=nb, nk=nk, shift=shift, scale=scale, pred=pred, objf=float(p["objf"]))
    m.cleanup()
    a = np.atleast_2d(np.asarray(prm["a"], float))              # (na, ny)
    b = np.asarray(prm["b"], float)                              # (ny, nb+nk, nu)
    ny, nu = Y.shape[1], U.shape[1]
    if b.ndim == 2:
        b = b.reshape(ny, -1, nu)
    if a.shape[0] != na:
        a = a.reshape(na, ny)
    # the same scaling sysid used, to put the coefficients back into engineering units
    yr = np.maximum(1.0, Y.max(0) - Y.min(0)) if scale else np.ones(ny)
    ur = np.maximum(1.0, U.max(0) - U.min(0)) if scale else np.ones(nu)

    def simulate(Uabs):
        dU = (Uabs - Uabs[0]) / ur
        N = len(dU); dy = np.zeros((N, ny))
        for k in range(N):
            for i in range(ny):
                v = 0.0
                for q in range(na):
                    if k - 1 - q >= 0: v += a[q, i] * dy[k - 1 - q, i]
                for j in range(nu):
                    for q in range(b.shape[1]):
                        if k - 1 - q >= 0: v += b[i, q, j] * dU[k - 1 - q, j]
                dy[k, i] = v
        return dy * yr

    table = []
    for i in range(ny):
        sa = a[:, i].sum()
        for j in range(nu):
            g = b[i, :, j].sum() / (1 - sa) * yr[i] / ur[j]
            table.append({"pair": [i, j], "name": "Steady-state gain", "value": float(g),
                          "note": f"{ctx['y_names'][i]} per unit {ctx['u_names'][j]}"})
            table.append({"pair": [i, j], "name": "b coefficients", "value": None,
                          "text": " ".join(fmt(v, 4) for v in b[i, :, j])})
        table.append({"pair": [i, None], "name": "a coefficients", "value": None,
                      "text": " ".join(fmt(v, 4) for v in a[:, i])})
    poles = [np.abs(np.roots(np.concatenate(([1.0], -a[:, i])))).max() if na else 0 for i in range(ny)]
    notes = ["Warning: unstable output dynamics (a pole outside the unit circle)."] if max(poles) >= 1 else []
    k_out = na + nu * nb + (1 if shift == "calc" else 0)
    return {"simulate": simulate, "table": table, "notes": notes, "k": [k_out] * ny, "k_total": k_out * ny,
            "export": {"form": "GEKKO ARX (scaled)", "Ts": Ts, "a": a.tolist(), "b": b.tolist(),
                       "u_range": ur.tolist(), "y_range": yr.tolist()}}


# ---------------------------------------------------------------- FOPDT / SOPDT by dynamic estimation
def _fit_fopdt(ctx):
    from gekko import GEKKO
    p, U, Y, Ts = ctx["params"], ctx["U"], ctx["Y"], ctx["Ts"]
    ny, nu, N = Y.shape[1], U.shape[1], len(U)
    if N > 4000:
        raise FitError(f"{N} samples is a lot for one estimation problem. Use a longer sample interval.")
    order = int(p["order"])
    th = per_input(p["deadtime"], nu, "Dead time")
    thn = [int(round(v / Ts)) for v in th]
    tau0 = float(p["tau0"])
    dU, dY = U - U[0], Y - Y[0]
    K, T1, T2 = np.zeros((ny, nu)), np.zeros((ny, nu)), np.zeros((ny, nu))
    bias = np.zeros(ny)
    for i in range(ny):
        ctx["log"](f"GEKKO IMODE=5 estimation for {ctx['y_names'][i]}: {N} points, NODES={p['nodes']}, "
                   f"EV_TYPE={p['ev_type']}, solver {'IPOPT' if int(p['solver']) == 3 else 'APOPT'}")
        g0, c0 = ls_gains([delay(dU[:, j], thn[j]) for j in range(nu)], dY[:, i], tau0, Ts)
        m = GEKKO(remote=False)
        m.time = np.arange(N) * Ts
        c = m.FV(c0); c.STATUS = 1
        terms = []
        for j in range(nu):
            u = m.Param(value=delay(dU[:, j], thn[j]))
            k = m.FV(g0[j]); k.STATUS = 1
            t1 = m.FV(tau0, lb=Ts / 4, ub=1e6); t1.STATUS = 1
            x = m.Var(0.0)
            m.Equation(t1 * x.dt() == -x + u)
            if order == 2:
                t2 = m.FV(tau0 / 3, lb=Ts / 4, ub=1e6); t2.STATUS = 1
                x2 = m.Var(0.0)
                m.Equation(t2 * x2.dt() == -x2 + x)
                terms.append((k, t1, t2, x2))
            else:
                terms.append((k, t1, None, x))
        y = m.CV(value=dY[:, i]); y.FSTATUS = 1; y.STATUS = 1
        if int(p["ev_type"]) == 1:
            y.MEAS_GAP = float(p["meas_gap"])
        m.Equation(y == c + sum(k * x for k, _, _, x in terms))
        m.options.IMODE = 5
        m.options.EV_TYPE = int(p["ev_type"])
        m.options.NODES = int(p["nodes"])
        m.options.SOLVER = int(p["solver"])
        m.options.MAX_ITER = int(p["max_iter"])
        try:
            m.solve(disp=False)
        except Exception as e:                                       # GEKKO raises on solver failure
            raise FitError(f"GEKKO did not converge for {ctx['y_names'][i]}: {str(e).strip()[:300]}")
        finally:
            m.cleanup()
        bias[i] = c.NEWVAL
        for j, (k, t1, t2, _) in enumerate(terms):
            K[i, j], T1[i, j] = k.NEWVAL, t1.NEWVAL
            T2[i, j] = t2.NEWVAL if t2 is not None else 0.0
    thm = [thn for _ in range(ny)]
    table = []
    for i in range(ny):
        for j in range(nu):
            pair = [i, j]
            table += [{"pair": pair, "name": "Gain K", "value": float(K[i, j]),
                       "note": f"{ctx['y_names'][i]} per unit {ctx['u_names'][j]}"},
                      {"pair": pair, "name": "Time constant τ₁ (s)", "value": float(T1[i, j])}]
            if order == 2:
                table.append({"pair": pair, "name": "Time constant τ₂ (s)", "value": float(T2[i, j])})
            table.append({"pair": pair, "name": "Dead time θ (s)", "value": thn[j] * Ts, "note": "set, not fitted"})
        table.append({"pair": [i, None], "name": "Offset fitted", "value": float(bias[i])})
    k_out = 1 + nu * (order + 1)                     # offset, then a gain and 1 or 2 time constants per input
    return {"simulate": lambda Uabs: sim_fopdt(K, T1, T2, thm, Uabs - Uabs[0], Ts), "table": table, "notes": [],
            "k": [k_out] * ny, "k_total": k_out * ny,
            "export": {"form": "first/second order plus dead time", "K": K.tolist(), "tau1": T1.tolist(),
                       "tau2": T2.tolist(), "deadtime_s": [[v * Ts for v in thn]] * ny}}


LIB["structures"] = [
    {"id": "arx", "name": "ARX (sysid)", "family": "Input–output polynomial", "linear": True,
     "about": "GEKKO's built-in identifier, m.sysid. Fits an autoregressive model with exogenous inputs; "
              "'Simulation error' fits the free-running model (output error), which predicts better but is slower.",
     "params": [P("na", "Output lags na", "int", 2, 1, 20), P("nb", "Input lags nb", "int", 3, 1, 60),
                P("nk", "Input delay nk (samples)", "int", 0, 0, 100),
                P("pred", "Fit to", "choice", "meas", choices=[["meas", "One step ahead (ARX, fast)"],
                  ["model", "Simulation error (output error)"]], group="fit"),
                P("shift", "Offset", "choice", "calc", choices=[["calc", "Fit a constant"], ["mean", "Subtract the mean"],
                  ["init", "Subtract the first values"], ["none", "None"]], group="fit"),
                P("scale", "Scale data to 0–1", "bool", True, group="fit"),
                P("objf", "Objective weight", "float", 100.0, 0.001, 1e6, group="fit",
                  help="For simulation-error fitting: weight on the error against the small penalty on coefficients.")],
     "fit": _fit_arx},
    {"id": "fopdt", "name": "FOPDT / SOPDT", "family": "Transfer function (continuous)", "linear": True,
     "about": "First- or second-order plus dead time for every input–output pair, written as differential "
              "equations and fitted by GEKKO's dynamic estimation (IMODE 5). The everyday APC model.",
     "params": [P("order", "Order", "choice", 1, choices=[[1, "First order"], [2, "Second order"]]),
                P("deadtime", "Dead time (s)", "text", "20", help="One value, or one per input separated by commas."),
                P("tau0", "Initial time constant guess (s)", "float", 120.0, 1, 1e5, group="fit"),
                P("ev_type", "Error measure", "choice", 2, choices=[[2, "Squared error"], [1, "Absolute error (robust to outliers)"]],
                  group="fit"),
                P("meas_gap", "Dead band for absolute error", "float", 0.0, 0.0, 1e6, group="fit",
                  help="With absolute error: errors smaller than this cost nothing."),
                P("nodes", "Collocation nodes per step", "int", 2, 2, 6, group="fit"),
                P("solver", "Solver", "choice", 3, choices=[[3, "IPOPT"], [1, "APOPT"]], group="fit"),
                P("max_iter", "Maximum iterations", "int", 300, 10, 5000, group="fit")],
     "fit": _fit_fopdt},
    {"id": "ss", "name": "State space", "family": "State space", "linear": True, "planned": True,
     "about": "m.state_space(A, B, C, D) for a model you already have. GEKKO does not identify A, B, C from data."},
    {"id": "ml", "name": "Machine learning", "family": "Data-driven nonlinear", "linear": False, "planned": True,
     "about": "gekko.ML: Gaussian process, neural networks and other scikit-learn models inside GEKKO equations."},
    {"id": "fp", "name": "First principles", "family": "Mechanistic", "linear": False, "planned": True,
     "about": "Your own differential equations with parameters fitted by IMODE 5."},
]
