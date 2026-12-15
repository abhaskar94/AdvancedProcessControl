"""SIPPY (Systems Identification Package for PYthon, University of Pisa): classic linear identification."""
import numpy as np

from .base import P, FitError, fmt, sim_ss, sim_tf, zpoly_to_zinv

LIB = {"id": "sippy", "name": "SIPPY", "package": "sippy_unipi", "dist": "sippy-unipi", "by": "University of Pisa",
       "about": "A system identification toolbox: the input–output polynomial models and subspace "
                "state-space methods that industrial APC identification tools are built on. Linear models only.",
       "structures": []}

CENTER = P("centering", "Centre the data", "choice", "MeanVal", choices=[["MeanVal", "Subtract the mean"],
           ["InitVal", "Subtract the first values"], ["None", "No centring"]], group="fit",
           help="Identification works on deviations from an operating point.")
DELAY = P("theta", "Dead time (samples)", "int", 1, 0, 200, help="Pure delay before an input shows in the outputs, "
          "in samples of the chosen interval. Same for every input–output pair.")


def _io(method, orders_fn, params, mode_key=None, mode_choices=None, about=""):
    ps = list(params) + [DELAY]
    if mode_key:
        ps.append(P("mode", "Estimation method", "choice", mode_choices[0][0], choices=mode_choices, group="fit"))
    ps += [CENTER, P("max_iterations", "Maximum iterations", "int", 200, 10, 5000, group="fit",
                     help="For the iterative and optimisation-based methods.")]
    return {"id": method.lower(), "name": method, "family": "Input–output polynomial", "linear": True,
            "about": about, "params": ps, "fit": lambda ctx: _fit_io(method, orders_fn, mode_key, ctx)}


def _fit_io(method, orders_fn, mode_key, ctx):
    import sippy_unipi as sp
    p, U, Y = ctx["params"], ctx["U"], ctx["Y"]
    kw = {f"{method}_orders": orders_fn(p), "centering": p["centering"], "tsample": ctx["Ts"],
          "max_iterations": int(p.get("max_iterations", 200))}
    if mode_key:
        kw[mode_key] = p["mode"]
    ctx["log"](f"SIPPY system_identification(method='{method}', {', '.join(f'{k}={v}' for k, v in kw.items())})")
    m = sp.system_identification(Y.T, U.T, method, **kw)
    G = m.G
    ny, nu = Y.shape[1], U.shape[1]
    nd = [[zpoly_to_zinv(G.num[i][j], G.den[i][j]) for j in range(nu)] for i in range(ny)]
    table, unstable = [], False
    for i in range(ny):
        for j in range(nu):
            b, a = nd[i][j]
            poles = np.roots(a) if len(a) > 1 else []
            if len(poles) and np.max(np.abs(poles)) >= 1:
                unstable = True
            gain = float(np.sum(b) / np.sum(a)) if abs(np.sum(a)) > 1e-12 else float("nan")
            table.append({"pair": [i, j], "name": "Steady-state gain", "value": gain,
                          "note": f"{ctx['y_names'][i]} per unit {ctx['u_names'][j]}"})
            table.append({"pair": [i, j], "name": "B(q⁻¹)", "value": None, "text": " ".join(fmt(v, 4) for v in b)})
            table.append({"pair": [i, j], "name": "A(q⁻¹)", "value": None, "text": " ".join(fmt(v, 4) for v in a)})
    notes = ["Warning: the identified model has poles outside the unit circle (unstable)."] if unstable else []
    o = {k: int(p.get(k, 0)) for k in ("na", "nb", "nc", "nd", "nf")}
    k_out = {"FIR": nu * o["nb"], "ARX": o["na"] + nu * o["nb"], "ARMAX": o["na"] + nu * o["nb"] + o["nc"],
             "OE": nu * (o["nb"] + o["nf"]), "BJ": nu * (o["nb"] + o["nf"]) + o["nc"] + o["nd"]}[method]
    return {"simulate": lambda Uabs: sim_tf(nd, Uabs - Uabs[0]), "table": table, "notes": notes,
            "k": [k_out] * ny, "k_total": k_out * ny,
            "export": {"form": "discrete transfer functions", "Ts": ctx["Ts"],
                       "num_den": [[[list(map(float, b)), list(map(float, a))] for b, a in row] for row in nd]}}


def _ss(method, about):
    ps = [P("order", "Model order", "int", 0, 0, 30, help="Number of states. 0 = choose from the singular values."),
          P("threshold", "Order threshold", "float", 0.1, 0.0, 1.0, step=0.01, group="fit",
            help="With automatic order: keep singular values above this fraction of the largest."),
          P("max_order", "Highest order tried", "int", 10, 1, 40, group="fit"),
          P("f", "Future horizon f (samples)", "int", 20, 2, 200, group="fit",
            help="How far ahead the method looks. Longer than the slowest response helps."),
          P("p", "Past horizon p (samples)", "int", 20, 2, 200, group="fit"),
          P("D_required", "Direct feed-through (D matrix)", "bool", False, group="model"),
          P("A_stability", "Force a stable A matrix", "bool", True, group="fit"),
          CENTER]
    return {"id": method.lower(), "name": method, "family": "Subspace state space", "linear": True, "about": about,
            "params": ps, "fit": lambda ctx: _fit_ss(method, ctx)}


def _fit_ss(method, ctx):
    import sippy_unipi as sp
    p, U, Y = ctx["params"], ctx["U"], ctx["Y"]
    kw = {"centering": p["centering"], "tsample": ctx["Ts"], "SS_f": int(p["f"]), "SS_p": int(p["p"]),
          "SS_threshold": float(p["threshold"]), "SS_max_order": int(p["max_order"]),
          "SS_D_required": bool(p["D_required"]), "SS_A_stability": bool(p["A_stability"])}
    if int(p["order"]) > 0:
        kw["SS_fixed_order"] = int(p["order"])
    ctx["log"](f"SIPPY system_identification(method='{method}', {', '.join(f'{k}={v}' for k, v in kw.items())})")
    m = sp.system_identification(Y.T, U.T, method, **kw)
    A, B, C, D = (np.atleast_2d(np.asarray(M, float)) for M in (m.A, m.B, m.C, m.D))
    n = A.shape[0]
    try:
        G0 = C @ np.linalg.solve(np.eye(n) - A, B) + D
    except np.linalg.LinAlgError:
        G0 = np.full((C.shape[0], B.shape[1]), np.nan)
    rho = float(np.max(np.abs(np.linalg.eigvals(A)))) if n else 0.0
    table = [{"name": "Model order (states)", "value": n},
             {"name": "Largest pole magnitude", "value": rho, "note": "below 1 means stable"}]
    for i in range(G0.shape[0]):
        for j in range(G0.shape[1]):
            table.append({"pair": [i, j], "name": "Steady-state gain", "value": float(G0[i, j]),
                          "note": f"{ctx['y_names'][i]} per unit {ctx['u_names'][j]}"})
    ny_, nu_ = C.shape[0], B.shape[1]
    k = n * (nu_ + ny_) + (ny_ * nu_ if p["D_required"] else 0)     # free parameters of a canonical form
    return {"simulate": lambda Uabs: sim_ss(A, B, C, D, Uabs - Uabs[0]), "table": table,
            "k": [k] * ny_, "k_total": k, "k_shared": True,
            "notes": [] if rho < 1 else ["Warning: the identified A matrix is unstable."],
            "export": {"form": "discrete state space", "Ts": ctx["Ts"], "A": A.tolist(), "B": B.tolist(),
                       "C": C.tolist(), "D": D.tolist()}}


NA = P("na", "Output lags na", "int", 2, 0, 20, help="Order of A(q): how many past outputs.")
NB = P("nb", "Input lags nb", "int", 2, 1, 60, help="Order of B(q): how many past inputs.")
NC = P("nc", "Noise lags nc", "int", 1, 0, 20, help="Order of the noise model C(q).")
ND = P("nd", "Noise lags nd", "int", 1, 0, 20, help="Order of the noise model D(q).")
NF = P("nf", "Denominator nf", "int", 2, 1, 20, help="Order of F(q), the dynamics of the input path.")

LIB["structures"] = [
    {"id": "fir", "name": "FIR", "family": "Input–output polynomial", "linear": True,
     "about": "Finite impulse response: the output is a weighted sum of past inputs. The model form behind "
              "dynamic matrix control (DMC). Needs enough coefficients to cover the full settling time.",
     "params": [P("nb", "Coefficients nb", "int", 40, 1, 400, help="Samples of response. Cover the settling time."),
                DELAY, P("mode", "Estimation method", "choice", "LLS", choices=[["LLS", "Least squares"],
                ["RLLS", "Recursive least squares"]], group="fit"), CENTER],
     "fit": lambda ctx: _fit_io("FIR", lambda p: [int(p["nb"]), int(p["theta"])], "FIR_mod", ctx)},
    _io("ARX", lambda p: [int(p["na"]), int(p["nb"]), int(p["theta"])], [NA, NB], "ARX_mod",
        [["LLS", "Least squares"], ["RLLS", "Recursive least squares"], ["OPT", "Optimisation"]],
        "Autoregressive with exogenous input: A(q) y = B(q) u + e. Fast and linear in the parameters, "
        "but noise enters through A, which biases the dynamics."),
    _io("ARMAX", lambda p: [int(p["na"]), int(p["nb"]), int(p["nc"]), int(p["theta"])], [NA, NB, NC], "ARMAX_mod",
        [["ILLS", "Iterative least squares"], ["RLLS", "Recursive least squares"], ["OPT", "Optimisation"]],
        "ARX plus a moving-average noise model: A(q) y = B(q) u + C(q) e."),
    _io("OE", lambda p: [int(p["nb"]), int(p["nf"]), int(p["theta"])], [NB, NF], "OE_mod",
        [["OPT", "Optimisation"], ["RLLS", "Recursive least squares"], ["EOE", "Extended output error"]],
        "Output error: y = B(q)/F(q) u + e. Fits the simulated output, not one-step predictions, so it suits "
        "models used for control prediction."),
    _io("BJ", lambda p: [int(p["nb"]), int(p["nc"]), int(p["nd"]), int(p["nf"]), int(p["theta"])],
        [NB, NC, ND, NF], None, None,
        "Box–Jenkins: separate dynamics for the input path, B/F, and the noise, C/D. The most general "
        "input–output form."),
    _ss("N4SID", "Numerical algorithm for subspace state-space identification. Finds a state-space model "
                 "directly, without choosing polynomial orders: a natural fit for multivariable processes."),
    _ss("MOESP", "Multivariable output-error state-space subspace method."),
    _ss("CVA", "Canonical variate analysis: a subspace method used in some industrial identification tools."),
]
