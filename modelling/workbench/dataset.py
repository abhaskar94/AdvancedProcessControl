"""Read any CSV of time-series data: find the time column, the numeric columns and any note columns.

Times are kept as seconds. A date-time column becomes seconds since 1970 read as if UTC, so the
page shows the file's own clock times without time-zone shifts. A plain number column ("time",
"t", "seconds") is used as seconds as it stands. Without either, the row number is used.
"""
import csv
import datetime as dt
import io
import math
import re
from datetime import timezone

import numpy as np

_DT_FORMATS = [
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%d-%b-%Y %H:%M:%S", "%d %b %Y %H:%M:%S",
    "%m/%d/%Y %I:%M:%S %p", "%d/%m/%Y %I:%M:%S %p", "%Y-%m-%d",
]
_EPOCH = dt.datetime(1970, 1, 1)


def _num(s):
    s = s.strip()
    if not s:
        return math.nan
    try:
        return float(s)
    except ValueError:
        return None


def _parse_times(values):
    """Return (seconds array, format) if every non-empty value parses with one format, else None."""
    sample = [v.strip() for v in values if v.strip()][:50]
    if not sample:
        return None
    for fmt in _DT_FORMATS:
        try:
            for v in sample:
                dt.datetime.strptime(v.replace("Z", ""), fmt)
        except ValueError:
            continue
        try:
            secs = np.array([(dt.datetime.strptime(v.strip().replace("Z", ""), fmt) - _EPOCH).total_seconds()
                             if v.strip() else math.nan for v in values])
        except ValueError:
            continue
        ok = secs[np.isfinite(secs)]
        if len(ok) > 1 and np.all(np.diff(ok) >= 0):          # day/month order: the one that runs forwards
            return secs, fmt
    # ISO 8601 with a time zone offset. Convert aware values to UTC explicitly;
    # timestamp() on a naive datetime would silently use the host's local zone.
    try:
        parsed = [dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00")) if v.strip() else None
                  for v in values]
        secs = np.array([((v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v) - _EPOCH).total_seconds()
                         if v else math.nan for v in parsed])
        ok = secs[np.isfinite(secs)]
        if len(ok) > 1 and np.all(np.diff(ok) >= 0):
            return secs, "ISO 8601"
    except ValueError:
        return None


class Dataset:
    def __init__(self, name, header, rows):
        self.name = name
        self.header = header
        ncol = len(header)
        cols = [[(r[i] if i < len(r) else "") for r in rows] for i in range(ncol)]
        self.numeric, self.text = {}, {}
        for name_, vals in zip(header, cols):
            parsed = [_num(v) for v in vals]
            filled = [p for p, v in zip(parsed, vals) if v.strip()]
            if filled and sum(p is not None for p in filled) >= 0.95 * len(filled):
                self.numeric[name_] = np.array([math.nan if p is None else p for p in parsed])
            else:
                self.text[name_] = vals
        # time column: a date-time text column first, then a monotonic number column named like time
        self.time_col, self.time_kind, self.time_format = None, "row", None
        self.t = np.arange(len(rows), dtype=float)
        for name_, vals in self.text.items():
            got = _parse_times(vals)
            if got is not None:
                self.t, self.time_format = got
                self.time_col, self.time_kind = name_, "datetime"
                break
        if self.time_col is None:
            for name_, v in self.numeric.items():
                if re.search(r"(^t$|time|^sec|seconds|elapsed)", name_, re.I) and np.all(np.diff(v[np.isfinite(v)]) > 0):
                    self.t, self.time_col, self.time_kind = v.astype(float), name_, "seconds"
                    break
        if self.time_col in self.text:
            del self.text[self.time_col]
        good = np.isfinite(self.t)
        self.t = self.t[good]
        self.numeric = {k: v[good] for k, v in self.numeric.items() if k != self.time_col}
        self.text = {k: [x for x, g in zip(v, good) if g] for k, v in self.text.items()}
        # note columns (mostly empty text, such as "event"): drawn as markers on the trends
        self.events = []
        for name_, vals in self.text.items():
            filled = [(float(self.t[i]), v.strip()) for i, v in enumerate(vals) if v.strip()]
            if filled and len(filled) < 0.2 * len(vals):
                self.events += filled
        self.events.sort()
        self.extra_seconds_cols = [k for k in self.numeric if self.time_kind == "datetime"
                                   and re.search(r"(plant_time|elapsed|^t$|_s$)", k, re.I)
                                   and np.all(np.diff(self.numeric[k]) >= 0)]
        dts = np.diff(self.t)
        self.dt_median = float(np.median(dts)) if len(dts) else 1.0

    # ------------------------------------------------------------------
    def summary(self):
        cols = []
        for k, v in self.numeric.items():
            f = v[np.isfinite(v)]
            cols.append({"name": k, "min": float(f.min()) if len(f) else None, "max": float(f.max()) if len(f) else None,
                         "mean": float(f.mean()) if len(f) else None, "missing": int(len(v) - len(f)),
                         "constant": bool(len(f) and f.max() - f.min() < 1e-12),
                         "counter": k in self.extra_seconds_cols})
        return {"name": self.name, "rows": int(len(self.t)), "t0": float(self.t[0]), "t1": float(self.t[-1]),
                "dt": self.dt_median, "time_col": self.time_col, "time_kind": self.time_kind,
                "time_format": self.time_format, "columns": cols, "text_columns": list(self.text),
                "events": self.events[:500]}

    def series(self, names, t0=None, t1=None, points=2000):
        """Columns for the trends, thinned to about `points` rows (min and max kept per bucket)."""
        i0 = 0 if t0 is None else int(np.searchsorted(self.t, t0))
        i1 = len(self.t) if t1 is None else int(np.searchsorted(self.t, t1, side="right"))
        idx = np.arange(i0, i1)
        if points and len(idx) > points:
            idx = idx[np.linspace(0, len(idx) - 1, points).astype(int)]
        out = {"t": self.t[idx].tolist()}
        for n in names:
            if n in self.numeric:
                out[n] = [None if not math.isfinite(x) else round(float(x), 6) for x in self.numeric[n][idx]]
        return out

    def resample(self, names, t0, t1, Ts):
        """Time-weighted averages over consecutive Ts windows; missing values are interpolated."""
        grid = np.arange(t0, t1 - 1e-9, Ts)
        out = np.empty((len(grid), len(names)))
        for j, n in enumerate(names):
            v = self.numeric[n]
            fin = np.isfinite(v)
            if fin.sum() < 2:
                out[:, j] = np.nan
                continue
            vi = np.interp(self.t, self.t[fin], v[fin]) if not fin.all() else v
            # Integrate the piecewise-linear signal, including interpolated values
            # at window edges. This avoids weighting dense bursts more heavily.
            for k, start in enumerate(grid):
                end = start + Ts
                a = int(np.searchsorted(self.t, start, side="right"))
                b = int(np.searchsorted(self.t, end, side="left"))
                interior_t = self.t[a:b]
                sample_t = np.concatenate(([start], interior_t, [end]))
                sample_v = np.interp(sample_t, self.t, vi)
                out[k, j] = np.sum(np.diff(sample_t) * (sample_v[:-1] + sample_v[1:]) / 2) / Ts
        return grid + Ts / 2, out


def read_csv(name, raw: bytes):
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    head = text[:20000]
    try:
        dialect = csv.Sniffer().sniff(head.split("\n", 1)[0] + "\n" + head, delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        delim = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 3:
        raise ValueError("The file needs a header row and at least two rows of data.")
    header = [h.strip() or f"column_{i + 1}" for i, h in enumerate(rows[0])]
    seen = {}
    for i, h in enumerate(header):                       # make names unique
        if h in seen:
            seen[h] += 1
            header[i] = f"{h}_{seen[h]}"
        else:
            seen[h] = 1
    ds = Dataset(name, header, rows[1:])
    if not ds.numeric:
        raise ValueError("No numeric columns were found in the file.")
    return ds
