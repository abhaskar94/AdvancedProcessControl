"""Library-neutral linear models for control.

A saved model holds either discrete transfer functions, one per input–output pair (coefficients in powers of
z^-1, as scipy's lfilter takes them), or a discrete state-space model. Both are in engineering units and in
deviation from an operating point:  y = y_op + G (u - u_op).  Any library's fitted model is turned into one of
these forms, so any controller can use any model.
"""
import math

import numpy as np
from scipy import sparse
from scipy.linalg import block_diag
from scipy.signal import tf2ss

FORMAT = "apc-model/1"


def _trim(b, a):
    """Pad b and a to one length; drop trailing zeros both share (a common factor of z^-1)."""
    b, a = np.atleast_1d(np.asarray(b, float)), np.atleast_1d(np.asarray(a, float))
    n = max(len(a), len(b))
    b, a = np.pad(b, (0, n - len(b))), np.pad(a, (0, n - len(a)))
    while n > 1 and b[-1] == 0 and a[-1] == 0:
        b, a, n = b[:-1], a[:-1], n - 1
    return b, a


def realize(d):
    """Neutral model -> (A, B, C, D) as numpy arrays (A may be large but is block diagonal for transfer functions)."""
    ny, nu = len(d["outputs"]), len(d["inputs"])
    if d["kind"] == "ss":
        s = d["ss"]
        A = np.asarray(s["A"], float).reshape(-1, max(1, len(s["A"])))
        n = A.shape[0] if len(s["A"]) else 0
        A = A if n else np.zeros((0, 0))
        B = np.asarray(s["B"], float).reshape(n, nu) if n else np.zeros((0, nu))
        C = np.asarray(s["C"], float).reshape(ny, n) if n else np.zeros((ny, 0))
        D = np.asarray(s.get("D") or np.zeros((ny, nu)), float).reshape(ny, nu)
        return A, B, C, D
    if d["kind"] != "tf":
        raise ValueError(f"Unknown model kind '{d['kind']}'.")
    blocks, bcols, crows = [], [], []
    D = np.zeros((ny, nu))
    for i in range(ny):
        for j in range(nu):
            pair = d["tf"][i][j]
            b, a = _trim(pair["b"], pair["a"])
            if not np.any(b):
                continue
            if a[0] == 0:
                raise ValueError("A transfer function denominator starts with zero.")
            b, a = b / a[0], a / a[0]
            if len(a) == 1:                         # a pure gain
                D[i, j] += b[0]
                continue
            Ap, Bp, Cp, Dp = tf2ss(b, a)
            D[i, j] += float(Dp[0, 0])
            blocks.append(Ap); bcols.append((j, Bp[:, 0])); crows.append((i, Cp[0]))
    n = sum(len(Ap) for Ap in blocks)
    A = block_diag(*blocks) if blocks else np.zeros((0, 0))
    B, C = np.zeros((n, nu)), np.zeros((ny, n))
    r = 0
    for Ap, (j, bc), (i, cr) in zip(blocks, bcols, crows):
        k = len(Ap)
        B[r:r + k, j] = bc
        C[i, r:r + k] = cr
        r += k
    return A, B, C, D


class LinearModel:
    """A neutral model ready to simulate: x+ = A x + B (u - u_op),  y = C x + D (u - u_op) + y_op."""

    def __init__(self, d):
        check(d)
        self.d = d
        self.Ts = float(d["Ts"])
        self.inputs = [v["name"] for v in d["inputs"]]
        self.outputs = [v["name"] for v in d["outputs"]]
        A, self.B, self.C, self.D = realize(d)
        self.n = A.shape[0]
        self.A = sparse.csr_matrix(A) if self.n > 60 else A          # block-diagonal models can be large
        self.u_op = np.asarray(d["u_op"], float)
        self.y_op = np.asarray(d["y_op"], float)
        self._gain = None

    def step(self, x, u):
        du = np.asarray(u, float) - self.u_op
        return self.A @ x + self.B @ du

    def output(self, x, u):
        return self.C @ x + self.D @ (np.asarray(u, float) - self.u_op) + self.y_op

    def simulate(self, U, x0=None):
        """Outputs for the input rows U (absolute), from state x0 (default: steady at U[0])."""
        U = np.atleast_2d(np.asarray(U, float))
        x = self.steady_state(U[0]) if x0 is None else np.array(x0, float)
        Y = np.zeros((len(U), len(self.outputs)))
        for k, u in enumerate(U):
            Y[k] = self.output(x, u)
            x = self.step(x, u)
        return Y

    def steady_state(self, u):
        """State at rest with the inputs held at u. Integrating models: the least-squares state."""
        if not self.n:
            return np.zeros(0)
        A = self.A.toarray() if sparse.issparse(self.A) else self.A
        rhs = self.B @ (np.asarray(u, float) - self.u_op)
        M = np.eye(self.n) - A
        try:
            return np.linalg.solve(M, rhs)
        except np.linalg.LinAlgError:
            return np.linalg.lstsq(M, rhs, rcond=None)[0]

    def step_response(self, N):
        """s[t] (t = 0..N): the change in every output t samples after a unit step in each input. Shape (N+1, ny, nu)."""
        ny, nu = len(self.outputs), len(self.inputs)
        S = np.zeros((N + 1, ny, nu))
        S[0] = self.D
        W = np.zeros((self.n, nu))
        for t in range(1, N + 1):
            W = self.A @ W + self.B
            S[t] = self.C @ W + self.D
        return S

    def gains(self):
        if self._gain is None:
            if not self.n:
                self._gain = self.D.copy()
            else:
                A = self.A.toarray() if sparse.issparse(self.A) else self.A
                try:
                    self._gain = self.C @ np.linalg.solve(np.eye(self.n) - A, self.B) + self.D
                except np.linalg.LinAlgError:
                    self._gain = np.full(self.D.shape, np.nan)
        return self._gain

    def stable(self):
        if not self.n:
            return True
        A = self.A.toarray() if sparse.issparse(self.A) else self.A
        return bool(np.max(np.abs(np.linalg.eigvals(A))) < 1 - 1e-9)

    def settling_steps(self, frac=0.95, limit=5000):
        """Samples until every pair's step response stays within (1 - frac) of its final value."""
        N = min(limit, 400)
        while True:
            S = self.step_response(N)
            fin = S[-1]
            ok = np.abs(S - fin) <= (1 - frac) * np.maximum(np.abs(fin), 1e-12)
            # last sample that was still outside the band, per pair
            bad = ~ok
            last = np.where(bad.any(0), N - np.argmax(bad[::-1], axis=0), 0)
            if last.max() < 0.8 * N or N >= limit:
                return int(last.max())
            N = min(limit, N * 3)


def check(d):
    """Light validation of a model dictionary (from a file or from Modeling)."""
    if not isinstance(d, dict) or d.get("format") != FORMAT:
        raise ValueError(f"Not a model file (format '{FORMAT}' expected).")
    for k in ("Ts", "inputs", "outputs", "kind", "u_op", "y_op"):
        if k not in d:
            raise ValueError(f"The model file has no '{k}'.")
    ny, nu = len(d["outputs"]), len(d["inputs"])
    if not (nu and ny) or not float(d["Ts"]) > 0:
        raise ValueError("The model needs inputs, outputs and a sample time above zero.")
    if len(d["u_op"]) != nu or len(d["y_op"]) != ny:
        raise ValueError("The operating point does not match the inputs and outputs.")
    if d["kind"] == "tf" and (len(d["tf"]) != ny or any(len(r) != nu for r in d["tf"])):
        raise ValueError("The transfer functions do not match the inputs and outputs.")
    if d["kind"] not in ("tf", "ss"):
        raise ValueError(f"Unknown model kind '{d['kind']}'.")
    return True


def fit_percent(y, yhat):
    e = y - yhat
    den = np.linalg.norm(y - y.mean())
    return float(100 * (1 - np.linalg.norm(e) / den)) if den > 0 else None


def finite(v):
    v = float(v)
    return v if math.isfinite(v) else None
