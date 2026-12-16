"""Linear model predictive control on a library-neutral model.

Each control interval:
  * bias = measured outputs - model outputs (constant over the horizon: offset-free for steady disturbances
    and model gain errors, the usual output-bias update);
  * free response = the model run P steps ahead with every input held (manipulated variables (MVs) at their
    last value, disturbance variables (DVs) at their current value);
  * moves: one change per MV at each of the first M steps (control horizon), held after that;
  * minimise   mean over the horizon of setpoint weight * ((y - reference) / CV span)^2
             + sum over the moves of      move weight     * (move / MV span)^2
             + a large penalty on any controlled variable (CV) limit violation (soft limits),
    subject to MV limits and the largest move per interval (hard).
  * reference: the setpoint, or a first-order path from the measurement to the setpoint (response time).
Spans are the ranges of each variable, so the weights compare across units.

The quadratic program is solved by qpOASES through CasADi, with OSQP and then scipy as fall-backs.
"""
import time

import numpy as np

SOFT = 1e4          # weight on a CV limit violation, relative to a setpoint weight of 1 per sample


class QP:
    """min 1/2 z'Hz + g'z  s.t.  lbx <= z <= ubx,  lba <= Az <= uba."""

    def __init__(self):
        self.name, self._solver, self._shape, self.failed = None, None, None, set()

    def solve(self, H, g, A, lba, uba, lbx, ubx):
        shape = (H.shape[0], A.shape[0])
        for name in [n for n in ("qpoases", "osqp") if n not in self.failed] + ["scipy"]:
            if name == "scipy":
                self.name = "scipy"
                return _scipy_qp(H, g, A, lba, uba, lbx, ubx)
            try:
                import casadi as ca
                if self._solver is None or self._shape != shape or self.name != name:
                    opts = {"printLevel": "none", "error_on_fail": False} if name == "qpoases" else \
                        {"error_on_fail": False, "osqp": {"verbose": False, "eps_abs": 1e-7, "eps_rel": 1e-7,
                                                          "max_iter": 20000, "polish": True}}
                    self._solver = ca.conic("mpc", name, {"h": ca.Sparsity.dense(*H.shape),
                                                          "a": ca.Sparsity.dense(*A.shape)}, opts)
                    self._shape, self.name = shape, name
                big = 1e20
                sol = self._solver(h=H, g=g, a=A, lba=np.maximum(lba, -big), uba=np.minimum(uba, big),
                                   lbx=np.maximum(lbx, -big), ubx=np.minimum(ubx, big))
                ok = self._solver.stats().get("success", True)
                return np.array(sol["x"]).ravel(), bool(ok)
            except Exception:                         # plugin missing or blocked: use the next solver from now on
                self._solver, self.name = None, None
                self.failed.add(name)
                continue


def _scipy_qp(H, g, A, lba, uba, lbx, ubx):
    from scipy.optimize import Bounds, LinearConstraint, minimize
    n = len(g)
    keep = np.isfinite(lba) | np.isfinite(uba)
    cons = [LinearConstraint(A[keep], lba[keep], uba[keep])] if keep.any() else []
    r = minimize(lambda z: 0.5 * z @ H @ z + g @ z, np.clip(np.zeros(n), lbx, ubx), jac=lambda z: H @ z + g,
                 bounds=Bounds(lbx, ubx), constraints=cons, method="SLSQP", options={"maxiter": 300})
    return r.x, bool(r.success)


def _num(v, default=None):
    try:
        f = float(v)
        return f if np.isfinite(f) else default
    except (TypeError, ValueError):
        return default


class LinearMPC:
    def __init__(self, model):
        self.m = model
        self.qp = QP()
        self._key, self._S = None, None

    def _step_matrix(self, P):
        if self._key != P:
            self._S = self.m.step_response(P)          # (P+1, ny, nu)
            self._key = P
        return self._S

    def free_response(self, x, u_hold, P):
        """Outputs at k+1..k+P with every input held at u_hold, from model state x."""
        m = self.m
        Y = np.zeros((P, len(m.outputs)))
        for i in range(P):
            x = m.step(x, u_hold)
            Y[i] = m.output(x, u_hold)
        return Y

    def solve(self, x, u_last, y_meas, cfg):
        """x: model state now; u_last: inputs (MVs at their last values, DVs at their current values);
        y_meas: measured outputs now. cfg: P, M, mvs [{auto, lo, hi, dmax, wmove, span}],
        cvs [{sp, wsp, tau, lo, hi, span}].
        Returns moves for every input and the predictions."""
        t0 = time.perf_counter()
        m, P, M = self.m, int(cfg["P"]), int(cfg["M"])
        ny, nu = len(m.outputs), len(m.inputs)
        u_last = np.asarray(u_last, float)
        bias = np.asarray(y_meas, float) - m.output(x, u_last)
        Yf = self.free_response(x, u_last, P) + bias               # (P, ny): where the outputs go with no moves
        S = self._step_matrix(P)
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
        out = {"bias": bias.tolist(), "free": Yf, "ref": R}
        if nm == 0:                                                  # nothing to move: predictions only
            out.update(du=np.zeros(nu), pred=Yf, plan=np.tile(u_last, (P, 1)), status="No MV in automatic.",
                       ms=1000 * (time.perf_counter() - t0), ok=True)
            return out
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
        z, ok = self.qp.solve(H, g, A, lba, uba, lbx, ubx)
        if z is None or not np.all(np.isfinite(z)):
            z, ok = np.zeros(nz), False
        dU = z[:M * nm].reshape(M, nm)
        if not ok:                                                   # never act on a failed solve
            dU[:] = 0.0
        pred = Yf + (Su @ dU.ravel()).reshape(P, ny)
        plan = np.tile(u_last, (P, 1))
        for jj, j in enumerate(mv):
            path = u_last[j] + np.cumsum(dU[:, jj])
            plan[:M, j] = path
            plan[M:, j] = path[-1]
        du = np.zeros(nu)
        du[mv] = dU[0]
        out.update(du=du, pred=pred, plan=plan, ok=ok, slack=z[M * nm:].tolist(),
                   status="Solved" if ok else "Solver failed: MVs held.", solver=self.qp.name,
                   ms=1000 * (time.perf_counter() - t0))
        return out
