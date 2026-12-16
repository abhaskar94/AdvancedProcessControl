"""do-mpc (TU Dortmund): model predictive control and moving horizon estimation on CasADi.

do-mpc has no identification routines of its own. A model is written as equations with unknown
parameters, and its moving horizon estimator (MHE) fits them: here the horizon covers the whole
training period, so the MHE solves one least-squares problem over all the data (batch estimation)."""
import math

import numpy as np

from .base import P, FitError, delay, lag, ls_gains, per_input, sim_fopdt

LIB = {"id": "dompc", "name": "do-mpc", "package": "do_mpc", "by": "TU Dortmund",
       "about": "A toolbox for nonlinear and robust MPC with moving horizon estimation, built on CasADi. "
                "Models are written as equations; the MHE estimates their parameters from data. "
                "Continuous or discrete models, solved with IPOPT.",
       "structures": []}


def _mhe_fit(ctx, Ycol, build, p_names, p0, p_lb, p_ub, nx, tvp_data, label):
    """Batch parameter estimation with do-mpc's MHE over the whole training period.

    build(model) declares states, tvp and parameters and returns the list of measurement expressions."""
    import do_mpc
    p, Y, Ts = ctx["params"], Ycol, ctx["Ts"]
    N, ny = Y.shape
    dY = Y - Y[0]
    model = do_mpc.model.Model("discrete")
    meas = build(model)
    model.set_variable("_u", "unused")                      # do-mpc needs one input; the data enter as tvp
    for i, e in enumerate(meas):
        model.set_meas(f"y{i}", e, meas_noise=True)
    model.setup()
    mhe = do_mpc.estimator.MHE(model, p_names)
    mhe.settings.n_horizon = N - 1
    mhe.settings.t_step = Ts
    mhe.settings.nlpsol_opts = {"ipopt.print_level": 0, "print_time": 0, "ipopt.sb": "yes",
                                "ipopt.max_iter": int(p["max_iter"]), "ipopt.tol": float(p["tol"])}
    # weight each output by its spread, so errors count as fractions of how much it moves; the steady-start
    # and regularisation weights are then on the same footing whatever the units
    sig = np.array([max(np.std(dY[:, i]), 1e-12) for i in range(ny)])
    mhe.set_default_objective(P_x=float(p["w_x0"]) * np.eye(nx), P_v=np.diag(1 / sig ** 2),
                              P_p=float(p["w_p"]) * np.eye(len(p_names)))
    for n, lo, hi in zip(p_names, p_lb, p_ub):
        if lo is not None: mhe.bounds["lower", "_p_est", n] = lo
        if hi is not None: mhe.bounds["upper", "_p_est", n] = hi
    tvp = mhe.get_tvp_template()
    nt = len(tvp["_tvp"])
    for k in range(nt):
        for name, col in tvp_data.items():
            tvp["_tvp", k, name] = col[min(k, N - 1)]
    mhe.set_tvp_fun(lambda t: tvp)
    yt = mhe.get_y_template()
    for k in range(len(yt["y_meas"])):
        for i in range(ny):
            yt["y_meas", k, f"y{i}"] = dY[k, i]
    mhe.set_y_fun(lambda t: yt)
    pt = mhe.get_p_template()
    mhe.set_p_fun(lambda t: pt)
    ctx["log"](f"do-mpc MHE ({label}): discrete model, horizon {N - 1} steps = whole training period, "
               f"{len(p_names)} parameters, {nx} states, IPOPT")
    mhe.setup()
    guess = dict(zip(p_names, p0))
    # do-mpc keeps the model's declaration order; its key list also holds an empty "default" entry
    order = [k for k in mhe._p_est.keys() if k in guess]
    mhe.x0 = np.zeros(nx)
    mhe.p_est0 = np.array([guess[n] for n in order], float)
    mhe.set_initial_guess()
    mhe.make_step(dY[-1])
    st = mhe.solver_stats.get("return_status", "")
    ctx["log"](f"IPOPT: {st}, {mhe.solver_stats.get('iter_count', '?')} iterations")
    if st not in ("Solve_Succeeded", "Solved_To_Acceptable_Level"):
        raise FitError(f"do-mpc's estimator did not converge ({st}). Try other initial guesses or more iterations.")
    est = dict(zip(order, np.array(mhe.opt_x_num["_p_est"]).ravel()))
    return np.array([est[n] for n in p_names])


COMMON_FIT = [
    P("tau0", "Initial time constant guess (s)", "float", 120.0, 1, 1e5, group="fit"),
    P("w_p", "Parameter regularisation", "float", 1e-6, 0.0, 1e3, group="fit",
      help="Weight pulling parameters towards the initial guess. 0 = none."),
    P("w_x0", "Weight on a steady start", "float", 1e4, 0.0, 1e8, group="fit",
      help="How strongly the model states are held at steady state at the first sample."),
    P("max_iter", "Maximum iterations", "int", 500, 10, 5000, group="fit"),
    P("tol", "Solver tolerance", "float", 1e-8, 1e-12, 1e-2, group="fit"),
]


def _fit_fopdt(ctx):
    import casadi as ca
    p, U, Y, Ts = ctx["params"], ctx["U"], ctx["Y"], ctx["Ts"]
    ny, nu = Y.shape[1], U.shape[1]
    order = int(p["order"])
    thn = [int(round(v / Ts)) for v in per_input(p["deadtime"], nu, "Dead time")]
    dU = U - U[0]
    lo_t, hi_t = math.log(Ts / 4), math.log(1e6)
    tau0 = float(p["tau0"])
    tvp = {f"u{j}": delay(dU[:, j], thn[j]) for j in range(nu)}
    K, T1, T2, bias = np.zeros((ny, nu)), np.zeros((ny, nu)), np.zeros((ny, nu)), np.zeros(ny)
    for i in range(ny):                                   # outputs share no parameters: one estimate each
        def build(m):
            ud = [m.set_variable("_tvp", f"u{j}") for j in range(nu)]
            tot = m.set_variable("_p", "c")
            for j in range(nu):
                k = m.set_variable("_p", f"K{j}")
                lt1 = m.set_variable("_p", f"lt{j}")
                x = m.set_variable("_x", f"x{j}")
                a1 = ca.exp(-Ts / ca.exp(lt1))
                m.set_rhs(f"x{j}", a1 * x + (1 - a1) * ud[j])
                out = x
                if order == 2:
                    lt2 = m.set_variable("_p", f"lu{j}")
                    x2 = m.set_variable("_x", f"z{j}")
                    a2 = ca.exp(-Ts / ca.exp(lt2))
                    m.set_rhs(f"z{j}", a2 * x2 + (1 - a2) * x)
                    out = x2
                tot = tot + k * out
            return [tot]

        g0, c0 = ls_gains([tvp[f"u{j}"] for j in range(nu)], Y[:, i] - Y[0, i], tau0, Ts)
        names, p0, lb, ub = ["c"], [c0], [None], [None]
        for j in range(nu):
            names += [f"K{j}", f"lt{j}"]; p0 += [g0[j], math.log(tau0)]; lb += [None, lo_t]; ub += [None, hi_t]
            if order == 2:
                names.append(f"lu{j}"); p0.append(math.log(tau0 / 3)); lb.append(lo_t); ub.append(hi_t)
        ctx["log"](f"Output {ctx['y_names'][i]}:")
        est = dict(zip(names, _mhe_fit(ctx, Y[:, i:i + 1], build, names, p0, lb, ub, nu * order, tvp,
                                       "first/second order plus dead time")))
        bias[i] = est["c"]
        for j in range(nu):
            K[i, j], T1[i, j] = est[f"K{j}"], math.exp(est[f"lt{j}"])
            T2[i, j] = math.exp(est[f"lu{j}"]) if order == 2 else 0.0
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


def _fit_hammerstein(ctx):
    import casadi as ca
    p, U, Y, Ts = ctx["params"], ctx["U"], ctx["Y"], ctx["Ts"]
    ny, nu = Y.shape[1], U.shape[1]
    deg = int(p["degree"])
    thn = [int(round(v / Ts)) for v in per_input(p["deadtime"], nu, "Dead time")]
    uref = U.mean(0)
    span = np.maximum(np.ptp(U, 0), 1e-9)
    # scaled input change from the training mean: keeps the polynomial coefficients similar in size
    sU = (U - uref) / span

    tvp = {}
    for j in range(nu):
        tvp[f"u{j}"] = delay(sU[:, j], thn[j])
        tvp[f"v{j}"] = np.full(len(U), sU[0, j])
    tau0 = float(p["tau0"])
    co, T = np.zeros((ny, nu, deg)), np.zeros((ny, nu))
    for i in range(ny):
        def build(m):
            ud = [m.set_variable("_tvp", f"u{j}") for j in range(nu)]
            u0 = [m.set_variable("_tvp", f"v{j}") for j in range(nu)]
            tot = m.set_variable("_p", "c")
            for j in range(nu):
                cj = [m.set_variable("_p", f"a{j}_{d}") for d in range(1, deg + 1)]
                lt = m.set_variable("_p", f"lt{j}")
                x = m.set_variable("_x", f"x{j}")
                f = sum(cj[d - 1] * ud[j] ** d for d in range(1, deg + 1))
                f0 = sum(cj[d - 1] * u0[j] ** d for d in range(1, deg + 1))
                a1 = ca.exp(-Ts / ca.exp(lt))
                m.set_rhs(f"x{j}", a1 * x + (1 - a1) * (f - f0))
                tot = tot + x
            return [tot]

        g0, c0 = ls_gains([tvp[f"u{j}"] - tvp[f"v{j}"] for j in range(nu)], Y[:, i] - Y[0, i], tau0, Ts)
        names, p0, lb, ub = ["c"], [c0], [None], [None]
        for j in range(nu):
            for d in range(1, deg + 1):
                names.append(f"a{j}_{d}"); p0.append(g0[j] if d == 1 else 0.0); lb.append(None); ub.append(None)
            names.append(f"lt{j}"); p0.append(math.log(tau0)); lb.append(math.log(Ts / 4)); ub.append(math.log(1e6))
        ctx["log"](f"Output {ctx['y_names'][i]}:")
        est = dict(zip(names, _mhe_fit(ctx, Y[:, i:i + 1], build, names, p0, lb, ub, nu, tvp,
                                       f"Hammerstein, degree {deg}")))
        for j in range(nu):
            co[i, j] = [est[f"a{j}_{d}"] for d in range(1, deg + 1)]
            T[i, j] = math.exp(est[f"lt{j}"])

    def simulate(Uabs):
        s = (Uabs - uref) / span
        out = np.zeros((len(Uabs), ny))
        for i in range(ny):
            for j in range(nu):
                v = delay(s[:, j], thn[j])
                f = sum(co[i, j, d] * v ** (d + 1) for d in range(deg))
                out[:, i] += lag(f - f[0], T[i, j], Ts)
        return out

    table = []
    for i in range(ny):
        for j in range(nu):
            pair = [i, j]
            g = co[i, j, 0] / span[j]
            table.append({"pair": pair, "name": "Gain at the training mean", "value": float(g),
                          "note": f"{ctx['y_names'][i]} per unit {ctx['u_names'][j]}; slope of the static curve"})
            for d in range(deg):
                table.append({"pair": pair, "name": f"Coefficient on ((u−ū)/span)^{d + 1}", "value": float(co[i, j, d])})
            table.append({"pair": pair, "name": "Time constant τ (s)", "value": float(T[i, j])})
            table.append({"pair": pair, "name": "Dead time θ (s)", "value": thn[j] * Ts, "note": "set, not fitted"})
    table.append({"name": "Input reference ū", "value": None, "text": ", ".join(f"{v:.4g}" for v in uref)})
    k_out = 1 + nu * (deg + 1)                       # offset, then polynomial coefficients and a time constant per input
    return {"simulate": simulate, "table": table, "k": [k_out] * ny, "k_total": k_out * ny,
            "notes": ["Nonlinear: the step responses depend on where the step starts and how big it is."],
            "export": {"form": "Hammerstein", "degree": deg, "u_ref": uref.tolist(), "u_span": span.tolist(),
                       "coeffs": co.tolist(), "tau": T.tolist(), "deadtime_s": [v * Ts for v in thn]}}


DEAD = P("deadtime", "Dead time (s)", "text", "20", help="One value, or one per input separated by commas.")
LIB["structures"] = [
    {"id": "fopdt", "name": "FOPDT / SOPDT", "family": "Transfer function", "linear": True,
     "about": "First- or second-order plus dead time for every input–output pair, written as a do-mpc "
              "discrete model (exact for a held input) and fitted with do-mpc's moving horizon estimator.",
     "params": [P("order", "Order", "choice", 1, choices=[[1, "First order"], [2, "Second order"]]), DEAD] + COMMON_FIT,
     "fit": _fit_fopdt},
    {"id": "hammerstein", "name": "Hammerstein", "family": "Block-oriented nonlinear", "linear": False,
     "about": "A static polynomial curve on each input, then first-order dynamics. Captures gains that change "
              "size or sign across the operating range, such as a yield that peaks with flow.",
     "params": [P("degree", "Polynomial degree", "choice", 2, choices=[[1, "1 (linear)"], [2, "2 (quadratic)"], [3, "3 (cubic)"]]),
                DEAD] + COMMON_FIT,
     "fit": _fit_hammerstein},
    {"id": "fp", "name": "First principles", "family": "Mechanistic", "linear": False, "planned": True,
     "about": "User-defined differential equations (continuous, solved by collocation), parameters fitted by the MHE."},
    {"id": "nn", "name": "Neural network", "family": "Data-driven nonlinear", "linear": False, "planned": True,
     "about": "do-mpc's sysid module imports trained networks through ONNX. Needs the full install (PyTorch, ONNX)."},
]
