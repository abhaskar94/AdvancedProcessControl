"""Linear model predictive control on a library-neutral model.

Each control interval:
  * with an estimator (estimator.py): the state comes from the Kalman filter, and its estimated disturbances are held
    over the horizon;
  * without one: bias = measured outputs - model outputs (constant over the horizon: offset-free for steady disturbances
    and model gain errors, the usual output-bias update). It can't hold an unstable process;
  * free response = the model run P steps ahead with every input held (manipulated variables (MVs) at their
    last value, disturbance variables (DVs) at their current value);
  * moves: one change per MV at each of the first M steps (control horizon), held after that;
  * minimise   mean over the horizon of setpoint weight * ((y - reference) / CV span)^2
             + sum over the moves of      move weight     * (move / MV span)^2
             + a large penalty on any controlled variable (CV) limit violation (soft limits),
    subject to MV limits and the largest move per interval (hard).
  * reference: the setpoint, or a first-order path from the measurement to the setpoint (response time).
Spans are the ranges of each variable, so the weights compare across units.

The matrices of the quadratic program depend only on the model, the horizons and the weights, so they are built once and
reused until one of those changes; each interval only fills in the vectors. qpOASES (through CasADi) solves it, with DAQP as
the backup. A solve that fails, or that ends outside a hard limit, moves nothing.
"""
import time

import numpy as np

SOFT = 1e4          # weight on a CV limit violation, relative to a setpoint weight of 1 per sample


class QP:
    """min 1/2 z'Hz + g'z  s.t.  lbx <= z <= ubx,  lba <= Az <= uba.

    qpOASES first; DAQP if qpOASES will not load or does not solve; SciPy only if neither loads."""

    def __init__(self):
        self.name, self.failed = None, set()
        self._conic, self._shape = None, None
        self._mats, self._dm = (None, None), None        # H and A already converted, reused while they are the same arrays

    def solve(self, H, g, A, lba, uba, lbx, ubx):
        answer = None
        for name, run in (("qpoases", self._qpoases), ("daqp", self._daqp), ("scipy", _scipy_qp)):
            if name in self.failed or (name == "scipy" and answer is not None):
                continue
            try:
                z, ok = run(H, g, A, lba, uba, lbx, ubx)
            except Exception:                            # not installed or blocked: skip it from now on
                self.failed.add(name)
                continue
            self.name, answer = name, (z, ok)
            if ok:
                break
        return answer if answer is not None else (np.zeros(len(g)), False)

    def _qpoases(self, H, g, A, lba, uba, lbx, ubx):
        import casadi as ca
        shape = (H.shape[0], A.shape[0])
        if self._conic is None or self._shape != shape:
            self._conic = ca.conic("mpc", "qpoases", {"h": ca.Sparsity.dense(*H.shape), "a": ca.Sparsity.dense(*A.shape)},
                                   {"printLevel": "none", "error_on_fail": False})
            self._shape = shape
        if self._mats[0] is not H or self._mats[1] is not A:
            self._mats, self._dm = (H, A), (ca.DM(H), ca.DM(A))
        big = 1e20
        sol = self._conic(h=self._dm[0], g=g, a=self._dm[1], lba=np.maximum(lba, -big), uba=np.minimum(uba, big),
                          lbx=np.maximum(lbx, -big), ubx=np.minimum(ubx, big))
        return np.array(sol["x"]).ravel(), bool(self._conic.stats().get("success", True))

    def _daqp(self, H, g, A, lba, uba, lbx, ubx):
        import daqp
        big = 1e30                                       # DAQP's infinity
        z, _, flag, _ = daqp.solve(np.ascontiguousarray(H), np.ascontiguousarray(g), np.ascontiguousarray(A),
                                   np.minimum(np.concatenate([ubx, uba]), big), np.maximum(np.concatenate([lbx, lba]), -big))
        return np.array(z, float).ravel(), flag == 1


def _scipy_qp(H, g, A, lba, uba, lbx, ubx):
    from scipy.optimize import Bounds, LinearConstraint, minimize
    n = len(g)
    keep = np.isfinite(lba) | np.isfinite(uba)
    cons = [LinearConstraint(A[keep], lba[keep], uba[keep])] if keep.any() else []
    r = minimize(lambda z: 0.5 * z @ H @ z + g @ z, np.clip(np.zeros(n), lbx, ubx), jac=lambda z: H @ z + g,
                 bounds=Bounds(lbx, ubx), constraints=cons, method="SLSQP", options={"maxiter": 300})
    Ax, tol = A @ r.x, 1e-6 * (1 + np.abs(r.x).max())             # SLSQP can stop outside the limits: that is a failed solve
    inside = np.all(Ax >= lba - tol) and np.all(Ax <= uba + tol) and np.all(r.x >= lbx - tol) and np.all(r.x <= ubx + tol)
    return r.x, bool(r.success and inside)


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
        self._pred_key, self._pred = None, None
        self._mat_key, self._mat = None, None

    def _prediction(self, P):
        """S (P+1, ny, nu): the step response. Phi (P*ny, n): what the state now does to the outputs at k+1..k+P."""
        if self._pred_key != P:
            m = self.m
            Phi, row = np.zeros((P, len(m.outputs), m.n)), m.C
            for i in range(P):
                row = (m.A.T @ row.T).T                                # C A^(i+1); A may be sparse
                Phi[i] = row
            self._pred_key, self._pred = P, (m.step_response(P), Phi.reshape(P * len(m.outputs), m.n))
        return self._pred

    def free_response(self, x, u_hold, P):
        """Outputs at k+1..k+P with every input held at u_hold, from model state x."""
        m = self.m
        S, Phi = self._prediction(P)
        return (Phi @ x).reshape(P, len(m.outputs)) + S[1:] @ (np.asarray(u_hold, float) - m.u_op) + m.y_op

    def _matrices(self, P, M, mv, wq, wr, span_y):
        """What does not change from one interval to the next: Su, H, the tracking gradient's Su'Q, and the constraint rows."""
        key = (P, M, tuple(mv), wq.tobytes(), wr.tobytes(), span_y.tobytes())
        if self._mat_key == key:
            return self._mat
        S, _ = self._prediction(P)
        ny, nm = len(span_y), len(mv)
        nd, nz = M * nm, M * nm + ny
        # dynamic matrix: effect of a unit move of MV j at step q on output c at step i (1..P), via s[i-q]
        Su = np.zeros((P * ny, nd))
        for q in range(M):
            Su[q * ny:, q * nm:(q + 1) * nm] = S[1:P - q + 1][:, :, mv].reshape((P - q) * ny, nm)
        SuQ = Su.T * np.tile(wq, P)
        H = np.zeros((nz, nz))
        H[:nd, :nd] = SuQ @ Su + np.diag(np.tile(wr, M))
        H[nd:, nd:] = np.diag(SOFT / span_y ** 2)
        H *= 2
        # rows: the running total of each MV's moves, then each CV's soft high and low limit at every step.
        # Every CV gets its rows, unbounded when it has no limit, so the problem keeps one shape.
        A = np.zeros((nd + 2 * P * ny, nz))
        for jj in range(nm):
            for q in range(M):
                A[jj * M + q, jj:(q + 1) * nm:nm] = 1.0
        for c in range(ny):
            r0 = nd + 2 * P * c
            A[r0:r0 + 2 * P:2, :nd] = A[r0 + 1:r0 + 2 * P:2, :nd] = Su[c::ny]
            A[r0:r0 + 2 * P:2, nd + c], A[r0 + 1:r0 + 2 * P:2, nd + c] = -1.0, 1.0
        self._mat_key, self._mat = key, (Su, SuQ, H, A)
        return self._mat

    def solve(self, x, u_last, y_meas, cfg, est=None):
        """x: model state now; u_last: inputs (MVs at their last values, DVs at their current values);
        y_meas: measured outputs now. cfg: P, M, mvs [{auto, lo, hi, dmax, wmove, span}],
        cvs [{sp, wsp, tau, lo, hi, span}]. est: the Kalman filter whose state x is.
        Returns moves for every input and the predictions."""
        t0 = time.perf_counter()
        m, P, M = self.m, int(cfg["P"]), int(cfg["M"])
        ny, nu = len(m.outputs), len(m.inputs)
        u_last = np.asarray(u_last, float)
        if est is not None:
            add = est.ahead(self._prediction(P)[0], P)
            bias = add[-1]
        else:
            add = bias = np.asarray(y_meas, float) - m.output(x, u_last)
        Yf = self.free_response(x, u_last, P) + add               # (P, ny): where the outputs go with no moves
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
        # objective in z = [moves (M*nm), slack per CV (ny)]
        nd, nz = M * nm, M * nm + ny
        span_u = np.array([cfg["mvs"][j]["span"] for j in mv], float)
        wr = np.array([_num(cfg["mvs"][j].get("wmove"), 1.0) for j in mv]) / span_u ** 2
        span_y = np.array([cv["span"] for cv in cfg["cvs"]], float)
        Su, SuQ, H, A = self._matrices(P, M, mv, wq, wr, span_y)
        # linear slack term: exact penalty, violations are used only when they must be
        g = 2 * np.concatenate([SuQ @ (Yf - R).ravel(), SOFT / span_y])
        # bounds on the moves and slacks
        lbx, ubx = np.full(nz, -np.inf), np.full(nz, np.inf)
        lbx[nd:] = 0.0
        lba, uba = np.full(A.shape[0], -np.inf), np.full(A.shape[0], np.inf)
        for jj, j in enumerate(mv):
            lo, hi = _num(cfg["mvs"][j].get("lo"), -np.inf), _num(cfg["mvs"][j].get("hi"), np.inf)
            dm = _num(cfg["mvs"][j].get("dmax"))
            reach = np.full(M, np.inf)
            if dm is not None and dm > 0:
                lbx[jj:nd:nm], ubx[jj:nd:nm] = -dm, dm
                reach = np.arange(1, M + 1) * dm
            # MV limits, widened if the MV starts outside them so the problem stays feasible
            if np.isfinite(lo):
                lba[jj * M:(jj + 1) * M] = np.minimum(lo, u_last[j] + reach) - u_last[j]
            if np.isfinite(hi):
                uba[jj * M:(jj + 1) * M] = np.maximum(hi, u_last[j] - reach) - u_last[j]
        # soft CV limits at every step of the horizon
        for c, cv in enumerate(cfg["cvs"]):
            lo, hi, r0 = _num(cv.get("lo")), _num(cv.get("hi")), nd + 2 * P * c
            if hi is not None:
                uba[r0:r0 + 2 * P:2] = hi - Yf[:, c]
            if lo is not None:
                lba[r0 + 1:r0 + 2 * P:2] = lo - Yf[:, c]
        z, ok = self.qp.solve(H, g, A, lba, uba, lbx, ubx)
        if z is None or not np.all(np.isfinite(z)):
            z, ok = np.zeros(nz), False
        dU = z[:nd].reshape(M, nm).copy()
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
        out.update(du=du, pred=pred, plan=plan, ok=ok, slack=z[nd:].tolist(),
                   status="Solved" if ok else "Solver failed: MVs held.", solver=self.qp.name,
                   ms=1000 * (time.perf_counter() - t0))
        return out
