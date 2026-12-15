"""Shared pieces for the library adapters: parameter specs, simulators for each model form, metrics.

Every fitted model gives a `simulate(U)` that takes inputs on the sample grid (absolute units) and
returns output *changes* from the first sample, assuming the process is steady there. The server runs it
once over training and validation together and adds the measured outputs at the start of training
("anchored" free-run simulation), the way an industrial model is checked against plant data.
"""
import math

import numpy as np

try:
    from scipy.signal import lfilter
except ImportError:                         # the reactor HMI itself needs only numpy
    def lfilter(b, a, x):
        """Small zero-state direct-form filter fallback for numpy-only installs."""
        b, a, x = np.asarray(b, float), np.asarray(a, float), np.asarray(x, float)
        if not len(a) or a[0] == 0:
            raise ValueError("Filter denominator must start with a non-zero coefficient.")
        y = np.zeros_like(x, dtype=float)
        for k in range(len(x)):
            stop = min(len(b), k + 1)
            y[k] = np.dot(b[:stop], x[k - stop + 1:k + 1][::-1])
            stop = min(len(a) - 1, k)
            if stop:
                y[k] -= np.dot(a[1:stop + 1], y[k - stop:k][::-1])
            y[k] /= a[0]
        return y


def P(key, label, kind, default, lo=None, hi=None, choices=None, help="", group="model", step=None):
    """One parameter on the Parameters step. group: 'model' (structure) or 'fit' (hyperparameter)."""
    d = {"key": key, "label": label, "kind": kind, "default": default, "help": help, "group": group}
    if lo is not None: d["min"] = lo
    if hi is not None: d["max"] = hi
    if step is not None: d["step"] = step
    if choices is not None: d["choices"] = choices        # list of [value, label]
    return d


class FitError(Exception):
    pass


def per_input(value, nu, name="value"):
    """'30' or '30, 0' -> list of nu floats."""
    parts = [p for p in str(value).replace(";", ",").split(",") if p.strip()]
    try:
        vals = [float(p) for p in parts] or [0.0]
    except ValueError:
        raise FitError(f"{name} must be a number, or one number per input separated by commas.")
    if len(vals) == 1:
        vals = vals * nu
    if len(vals) != nu:
        raise FitError(f"{name}: give one value, or {nu} values (one per input).")
    return vals


def delay(u, n):
    """Shift a column by n samples, holding the first value."""
    n = int(max(0, n))
    if n == 0:
        return u.copy()
    return np.concatenate((np.full(n, u[0]), u[:-n]))


# ---------------------------------------------------------------- simulators (output change from k = 0)
def sim_tf(num_den, dU):
    """num_den[i][j] = (b, a) in powers of z^-1. dU: input change from the first sample."""
    N, ny = dU.shape[0], len(num_den)
    Y = np.zeros((N, ny))
    for i in range(ny):
        for j, (b, a) in enumerate(num_den[i]):
            Y[:, i] += lfilter(b, a, dU[:, j])
    return Y


def zpoly_to_zinv(num, den):
    """Transfer function in powers of z (descending) -> (b, a) in powers of z^-1."""
    num = np.atleast_1d(np.asarray(num, float)); den = np.atleast_1d(np.asarray(den, float))
    num = np.trim_zeros(num, "f") if np.any(num) else np.array([0.0])
    den = np.trim_zeros(den, "f")
    b = np.concatenate((np.zeros(max(0, len(den) - len(num))), num))
    return b, den


def sim_ss(A, B, C, D, dU):
    A, B, C, D = (np.atleast_2d(np.asarray(M, float)) for M in (A, B, C, D))
    x = np.zeros(A.shape[0]); Y = np.zeros((dU.shape[0], C.shape[0]))
    for k in range(dU.shape[0]):
        Y[k] = C @ x + D @ dU[k]
        x = A @ x + B @ dU[k]
    return Y


def lag(u, tau, Ts):
    """First-order lag with unit gain, exact for a held input, starting at zero."""
    a = math.exp(-Ts / max(tau, 1e-9))
    return lfilter([0.0, 1.0 - a], [1.0, -a], u)


def sim_fopdt(K, T1, T2, theta_n, dU, Ts):
    """K, T1, T2: (ny, nu) arrays (T2 = 0 for first order). theta_n: (ny, nu) dead time in samples."""
    ny, nu = K.shape
    Y = np.zeros((dU.shape[0], ny))
    for i in range(ny):
        for j in range(nu):
            v = lag(delay(dU[:, j], theta_n[i][j]), T1[i, j], Ts)
            if T2[i, j] > 0:
                v = lag(v, T2[i, j], Ts)
            Y[:, i] += K[i, j] * v
    return Y


# ---------------------------------------------------------------- metrics
def metrics(y, yhat):
    """Per output: fit % (normalised root-mean-square error, as in identification tools), R², RMSE."""
    out = []
    for i in range(y.shape[1]):
        e = y[:, i] - yhat[:, i]
        ok = np.isfinite(e)
        if ok.sum() < 3:
            out.append({"fit": None, "r2": None, "rmse": None}); continue
        e = e[ok]; yi = y[ok, i]
        den = np.linalg.norm(yi - yi.mean())
        rmse = float(np.sqrt(np.mean(e ** 2)))
        fit = float(100 * (1 - np.linalg.norm(e) / den)) if den > 0 else None
        r2 = float(1 - np.sum(e ** 2) / den ** 2) if den > 0 else None
        fin = lambda v: v if v is not None and math.isfinite(v) else None
        out.append({"fit": fin(fit), "r2": fin(r2), "rmse": fin(rmse), "diverged": not math.isfinite(rmse)})
    return out


def fmt(v, d=4):
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "—"
    a = abs(v)
    if a != 0 and (a < 1e-3 or a >= 1e5):
        return f"{v:.3e}"
    return f"{v:.{d}g}"


def ls_gains(du_delayed, dy, tau0, Ts):
    """Starting gains for an estimator: least squares of the output change on each input passed through a
    first-order lag with the guessed time constant. Returns (gains per input, offset)."""
    X = np.column_stack([lag(u, tau0, Ts) for u in du_delayed] + [np.ones(len(dy))])
    coef, *_ = np.linalg.lstsq(X, dy, rcond=None)
    return [float(v) for v in coef[:-1]], float(coef[-1])
