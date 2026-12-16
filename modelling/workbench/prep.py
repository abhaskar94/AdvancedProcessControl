"""Data preparation before identification: noise filters per variable, scaling, and the training and validation ranges.

Every filter is zero phase (centred, or run forwards then backwards), so it removes noise without adding lag.
A filter that lags would add its own dynamics to the data, and the identified model would carry them.
"""
import numpy as np

from .libs.base import FitError

FILTERS = [
    {"id": "none", "name": "None"},
    {"id": "ma", "name": "Moving average", "param": "Window", "unit": "s"},
    {"id": "fo", "name": "First-order filter", "param": "Time constant", "unit": "s"},
    {"id": "median", "name": "Median (spikes)", "param": "Window", "unit": "s"},
]
SCALINGS = [
    {"id": "none", "name": "None"},
    {"id": "standard", "name": "Standardise (mean 0, standard deviation 1)"},
    {"id": "range", "name": "Range (0 to 1)"},
]


def _fill(x):
    """Interpolate gaps so the filters see a continuous signal; NaN stays where there is no data at all."""
    x = np.asarray(x, float)
    ok = np.isfinite(x)
    if ok.all() or ok.sum() < 2:
        return x
    i = np.arange(len(x))
    return np.interp(i, i[ok], x[ok])


def filter_signal(x, spec, Ts):
    """spec: {"type": "ma"|"fo"|"median"|"none", "value": seconds}. Returns a new array."""
    kind = (spec or {}).get("type", "none")
    if kind in (None, "", "none"):
        return np.asarray(x, float)
    try:
        sec = float(spec.get("value"))
    except (TypeError, ValueError):
        raise FitError("A filter needs a number of seconds.")
    if not sec > 0:
        raise FitError("A filter's window or time constant must be above zero.")
    x = _fill(x)
    if not np.isfinite(x).all():
        return x
    if kind == "ma":
        from scipy.ndimage import uniform_filter1d
        n = max(1, int(round(sec / Ts)))
        return uniform_filter1d(x, size=n, mode="nearest")
    if kind == "median":
        from scipy.ndimage import median_filter
        n = max(1, int(round(sec / Ts)))
        return median_filter(x, size=n, mode="nearest")
    if kind == "fo":
        from scipy.signal import filtfilt
        a = Ts / (sec + Ts)                                  # discrete first-order lag, run forwards then backwards
        if len(x) <= 9:
            return x
        return filtfilt([a], [1.0, a - 1.0], x, padtype="constant", padlen=min(len(x) - 1, 3 * int(sec / Ts) + 9))
    raise FitError(f"Unknown filter '{kind}'.")


def apply_filters(names, X, filters, Ts):
    out = X.copy()
    for j, n in enumerate(names):
        out[:, j] = filter_signal(X[:, j], (filters or {}).get(n), Ts)
    return out


class Scaler:
    """Scaling from the training rows; identity when kind is none."""

    def __init__(self, kind, U, Y):
        self.kind = kind or "none"
        if self.kind == "standard":
            self.mu, self.su = U.mean(0), U.std(0)
            self.my, self.sy = Y.mean(0), Y.std(0)
        elif self.kind == "range":
            self.mu, self.su = U.min(0), np.ptp(U, 0)
            self.my, self.sy = Y.min(0), np.ptp(Y, 0)
        elif self.kind == "none":
            self.mu, self.su = np.zeros(U.shape[1]), np.ones(U.shape[1])
            self.my, self.sy = np.zeros(Y.shape[1]), np.ones(Y.shape[1])
        else:
            raise FitError(f"Unknown scaling '{kind}'.")
        self.su = np.where(self.su > 1e-12, self.su, 1.0)
        self.sy = np.where(self.sy > 1e-12, self.sy, 1.0)

    def u(self, U):
        return (U - self.mu) / self.su

    def y(self, Y):
        return (Y - self.my) / self.sy

    def y_back(self, Ys):
        return Ys * self.sy + self.my

    def describe(self, u_names, y_names):
        if self.kind == "none":
            return None
        return {"kind": self.kind,
                "u": {n: [float(self.mu[i]), float(self.su[i])] for i, n in enumerate(u_names)},
                "y": {n: [float(self.my[i]), float(self.sy[i])] for i, n in enumerate(y_names)}}


def _segments(v):
    if not v:
        return []
    if isinstance(v[0], (int, float)):              # a single [t0, t1]
        v = [v]
    out = []
    for seg in v:
        a, b = float(seg[0]), float(seg[1])
        if not a < b:
            raise FitError("A period must end after it starts.")
        out.append([a, b])
    return sorted(out)


def ranges(req, t0_data, t1_data):
    """Training (one continuous period), validation and test (each any number of periods, or none).
    Older requests give t_start, t_split, t_end: training then validation."""
    if req.get("train"):
        tr = _segments(req["train"])
        va, te = _segments(req.get("val")), _segments(req.get("test"))
    else:
        t0, ts, t1 = float(req["t_start"]), float(req["t_split"]), float(req["t_end"])
        tr, va, te = [[t0, ts]], [[ts, t1]], []
    if len(tr) != 1:
        raise FitError("Training is one continuous period.")
    clip = lambda segs: [[max(a, t0_data), min(b, t1_data)] for a, b in segs if min(b, t1_data) > max(a, t0_data)]
    tr, va, te = clip(tr), clip(va), clip(te)
    if not tr:
        raise FitError("The training period lies outside the data.")
    tagged = [(a, b, "training") for a, b in tr] + [(a, b, "validation") for a, b in va] + [(a, b, "test") for a, b in te]
    tagged.sort()
    for (a1, b1, n1), (a2, b2, n2) in zip(tagged, tagged[1:]):
        if a2 < b1 - 1e-9:
            raise FitError(f"The {n1} and {n2} periods overlap." if n1 != n2 else f"Two {n1} periods overlap.")
    return tr[0], va, te


def mask(grid, segs):
    m = np.zeros(len(grid), bool)
    for a, b in segs:
        m |= (grid >= a) & (grid <= b)
    return m


def preview(ds, names, Ts, filters, t0=None, t1=None, points=1800):
    """The variables resampled at Ts over the whole file, raw and filtered, cut to [t0, t1] and thinned for the charts."""
    grid, X = ds.resample(names, float(ds.t[0]), float(ds.t[-1]), Ts)
    F = apply_filters(names, X, filters, Ts)
    keep = np.ones(len(grid), bool)
    if t0 is not None:
        keep &= grid >= t0
    if t1 is not None:
        keep &= grid <= t1
    idx = np.flatnonzero(keep)
    if len(idx) > points:
        idx = idx[np.linspace(0, len(idx) - 1, points).round().astype(int)]
    r = lambda v: None if not np.isfinite(v) else round(float(v), 7)
    return {"t": [round(float(v), 3) for v in grid[idx]],
            "raw": {n: [r(v) for v in X[idx, j]] for j, n in enumerate(names)},
            "prep": {n: [r(v) for v in F[idx, j]] for j, n in enumerate(names)},
            "samples": int(len(grid))}
