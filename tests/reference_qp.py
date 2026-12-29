"""The controller's quadratic program built the plain way, one step and one row at a time.

Slow, and only for tests/check_mpc.py: it checks that the fast build in apc/control/mpc.py gives the same problem.
"""
import numpy as np

from apc.control.mpc import SOFT, _num


def reference_qp(m, x, u_last, y_meas, cfg):
    """(H, g, A, lba, uba, lbx, ubx) for the same arguments as LinearMPC.solve."""
    P, M = int(cfg["P"]), int(cfg["M"])
    ny, nu = len(m.outputs), len(m.inputs)
    u_last = np.asarray(u_last, float)
    bias = np.asarray(y_meas, float) - m.output(x, u_last)
    Yf = np.zeros((P, ny))                                     # where the outputs go with no moves
    for i in range(P):
        x = m.step(x, u_last)
        Yf[i] = m.output(x, u_last) + bias
    S = m.step_response(P)
    mv = [j for j in range(nu) if cfg["mvs"][j].get("role") == "mv" and cfg["mvs"][j].get("auto")]
    nm = len(mv)
    Ts = m.Ts
    # the reference path for each CV
    R = np.zeros((P, ny)); wq = np.zeros(ny)
    for c, cv in enumerate(cfg["cvs"]):
        sp, w = _num(cv.get("sp")), _num(cv.get("wsp"), 0.0)
        if sp is None or w <= 0:
            R[:, c] = Yf[:, c]                                  # no setpoint: no tracking cost
            continue
        tau = _num(cv.get("tau"), 0.0)
        i = np.arange(1, P + 1)
        R[:, c] = sp - (sp - y_meas[c]) * np.exp(-i * Ts / tau) if tau > 0 else sp
        wq[c] = w / cv["span"] ** 2 / P                         # mean over the horizon: weights keep their
                                                                # meaning when the horizon changes
    # dynamic matrix: effect of a unit move of MV j at step q on output c at step i (1..P)
    Su = np.zeros((P * ny, M * nm))
    for q in range(M):
        for jj, j in enumerate(mv):
            col = q * nm + jj
            for i in range(q + 1, P + 1):                       # y(k+i) depends on a move at k+q via s[i-q]
                Su[(i - 1) * ny:i * ny, col] = S[i - q, :, j]
    # objective in z = [moves (M*nm), slack per CV (ny)]
    Q = np.tile(wq, P)
    span_u = np.array([cfg["mvs"][j]["span"] for j in mv])
    wr = np.array([_num(cfg["mvs"][j].get("wmove"), 1.0) for j in mv]) / span_u ** 2
    Rm = np.tile(wr, M)
    e = (Yf - R).ravel()
    nz = M * nm + ny
    H = np.zeros((nz, nz)); g = np.zeros(nz)
    H[:M * nm, :M * nm] = Su.T @ (Q[:, None] * Su) + np.diag(Rm)
    g[:M * nm] = Su.T @ (Q * e)
    span_y = np.array([cv["span"] for cv in cfg["cvs"]])
    H[M * nm:, M * nm:] = np.diag(SOFT / span_y ** 2)
    g[M * nm:] = SOFT / span_y                                     # linear term: exact penalty, violations are
    H, g = 2 * H, 2 * g                                         # used only when they must be
    # bounds on the moves and slacks
    lbx, ubx = np.full(nz, -np.inf), np.full(nz, np.inf)
    for q in range(M):
        for jj, j in enumerate(mv):
            dm = _num(cfg["mvs"][j].get("dmax"))
            if dm is not None and dm > 0:
                lbx[q * nm + jj], ubx[q * nm + jj] = -dm, dm
    lbx[M * nm:] = 0.0
    rows, lba, uba = [], [], []
    # MV limits on the running total of the moves, widened if the MV starts outside them so the QP stays feasible
    for jj, j in enumerate(mv):
        lo, hi = _num(cfg["mvs"][j].get("lo"), -np.inf), _num(cfg["mvs"][j].get("hi"), np.inf)
        dm = _num(cfg["mvs"][j].get("dmax"))
        for q in range(M):
            r = np.zeros(nz); r[[p * nm + jj for p in range(q + 1)]] = 1.0
            reach = (q + 1) * dm if dm and dm > 0 else np.inf
            lo_q = min(lo, u_last[j] + reach) if np.isfinite(lo) else -np.inf
            hi_q = max(hi, u_last[j] - reach) if np.isfinite(hi) else np.inf
            rows.append(r); lba.append(lo_q - u_last[j]); uba.append(hi_q - u_last[j])
    # soft CV limits at every step of the horizon
    for c, cv in enumerate(cfg["cvs"]):
        # every CV gets its rows, unbounded when it has no limit, so the problem keeps one shape
        lo, hi = _num(cv.get("lo")), _num(cv.get("hi"))
        for i in range(P):
            base = Su[i * ny + c]
            r = np.zeros(nz); r[:M * nm] = base; r[M * nm + c] = -1.0
            rows.append(r); lba.append(-np.inf); uba.append(np.inf if hi is None else hi - Yf[i, c])
            r = np.zeros(nz); r[:M * nm] = base; r[M * nm + c] = 1.0
            rows.append(r); lba.append(-np.inf if lo is None else lo - Yf[i, c]); uba.append(np.inf)
    A = np.array(rows) if rows else np.zeros((1, nz))
    lba = np.array(lba) if rows else np.array([-np.inf])
    uba = np.array(uba) if rows else np.array([np.inf])
    return H, g, A, lba, uba, lbx, ubx
