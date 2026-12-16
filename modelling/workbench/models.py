"""The library catalogue and the training run: prepare data, call the library, check the model."""
import importlib
import itertools
import math
import time
import traceback

import numpy as np

from . import export, prep
from .libs import base, dompc_lib, gekko_lib, sippy_lib
from .libs.base import FitError

LIBS = [dompc_lib.LIB, gekko_lib.LIB, sippy_lib.LIB]


def catalog():
    out = []
    for lib in LIBS:
        try:
            mod = importlib.import_module(lib["package"])
            ver = getattr(mod, "__version__", None)
            if ver is None:                                     # sippy_unipi has no __version__; ask pip's record
                try:
                    from importlib.metadata import version
                    ver = version(lib.get("dist", lib["package"]))
                except Exception:
                    ver = "?"
            ok, why = True, ""
        except Exception as e:                                  # not installed, or blocked
            ver, ok, why = None, False, str(e)[:200]
        out.append({"id": lib["id"], "name": lib["name"], "by": lib["by"], "about": lib["about"], "version": ver,
                    "available": ok, "why": why,
                    "structures": [{k: v for k, v in s.items() if k != "fit"} for s in lib["structures"]]})
    return out


def _structure(lib_id, st_id):
    for lib in LIBS:
        if lib["id"] == lib_id:
            for s in lib["structures"]:
                if s["id"] == st_id:
                    return lib, s
    raise FitError(f"Unknown model structure {lib_id}/{st_id}.")


def _cast(spec, v):
    k = spec["kind"]
    if v is None or v == "":
        v = spec["default"]
    try:
        if k == "int": v = int(round(float(v)))
        elif k == "float": v = float(v)
        elif k == "bool": v = v is True or str(v).lower() in ("true", "1", "on")
        elif k == "choice":
            vals = [c[0] for c in spec["choices"]]
            v = next((c for c in vals if str(c) == str(v)), spec["default"])
        else: v = str(v)
    except (TypeError, ValueError):
        raise FitError(f"{spec['label']}: '{v}' is not a valid value.")
    if k in ("int", "float"):
        if "min" in spec and v < spec["min"]: raise FitError(f"{spec['label']} must be at least {spec['min']}.")
        if "max" in spec and v > spec["max"]: raise FitError(f"{spec['label']} must be at most {spec['max']}.")
    return v


def train(ds, req, log):
    """req: library, structure, inputs, outputs, train [t0, t1], val and test [[t0, t1], ...] (or the older
    t_start, t_split, t_end),
    Ts, filters {name: {type, value}}, scaling none|standard|range, params, steps, step_horizon."""
    t_start = time.time()
    lib, st = _structure(req["library"], req["structure"])
    if st.get("planned"):
        raise FitError(f"{st['name']} is not in this prototype yet.")
    ins, outs = list(req["inputs"]), list(req["outputs"])
    if not ins or not outs:
        raise FitError("Choose at least one input and one output.")
    if set(ins) & set(outs):
        raise FitError("A column cannot be both an input and an output.")
    Ts = float(req["Ts"])
    if not Ts > 0:
        raise FitError("The sample interval must be above zero.")
    npred, nctrl = int(req.get("prediction_horizon", 20)), int(req.get("control_horizon", 5))
    if npred < 1 or nctrl < 1 or nctrl > npred:
        raise FitError("Use positive horizons, with the control horizon no longer than the prediction horizon.")
    tr, va, te = prep.ranges(req, float(ds.t[0]), float(ds.t[-1]))
    # one grid over every period; the model is fitted on the training rows only
    allseg = [tr] + va + te
    span0, span1 = min(a for a, _ in allseg), max(b for _, b in allseg)
    grid, X_raw = ds.resample(ins + outs, span0, span1, Ts)
    if not np.all(np.isfinite(X_raw)):
        raise FitError("Some chosen columns have no data in the chosen period.")
    filters = req.get("filters") or {}
    X = prep.apply_filters(ins + outs, X_raw, filters, Ts)
    U, Y = X[:, :len(ins)], X[:, len(ins):]
    Y_raw = X_raw[:, len(ins):]
    itr = np.flatnonzero((grid >= tr[0]) & (grid <= tr[1]))
    iva = np.flatnonzero(prep.mask(grid, va))
    ite = np.flatnonzero(prep.mask(grid, te))
    if len(itr) < 20:
        raise FitError(f"Only {len(itr)} training samples. Use a shorter sample interval or a longer training period.")
    a0, a1 = int(itr[0]), int(itr[-1]) + 1
    for j, n in enumerate(ins):
        if np.ptp(U[a0:a1, j]) < 1e-12:
            raise FitError(f"Input '{n}' does not move during training, so its effect cannot be identified.")
    params = {p["key"]: _cast(p, req.get("params", {}).get(p["key"])) for p in st["params"]}
    sc = prep.Scaler(req.get("scaling"), U[a0:a1], Y[a0:a1])
    used = [n for n in ins + outs if (filters.get(n) or {}).get("type", "none") != "none"]
    log(f"Data: {len(grid)} samples every {Ts:g} s; {len(itr)} for training, {len(iva)} for validation, {len(ite)} for test."
        + (f" Filtered: {', '.join(used)}." if used else "") + ("" if sc.kind == "none" else f" Scaling: {sc.kind}."))
    ctx = {"Ts": Ts, "U": sc.u(U[a0:a1]), "Y": sc.y(Y[a0:a1]), "u_names": ins, "y_names": outs, "params": params, "log": log}
    res = st["fit"](ctx)
    log(f"Fitted in {time.time() - t_start:.1f} s.")
    sim_scaled = res["simulate"]
    simulate = lambda Uin: sc.y_back(sim_scaled(sc.u(Uin)))          # physical units in, physical units out

    # one free run over every period, anchored to the measured outputs at the start only. Restarting at the
    # split assumed the plant was steady there; a split just after a step started the whole validation run from
    # the wrong state (B's validation fit fell from 49% to 0.4% when the split moved six minutes, 15 Dec 2026).
    n0 = max(1, min(int(round(30 / Ts)), 10))
    dy = simulate(U)
    pred = np.mean(Y[:n0], axis=0) - np.mean(dy[:n0], axis=0) + dy
    m_tr = base.metrics(Y[itr], pred[itr])
    # training residuals of the free-run prediction, for the information criteria
    sse, nobs = [], []
    for i in range(len(outs)):
        e = Y[itr, i] - pred[itr, i]
        ok = np.isfinite(e)
        sse.append(float(np.sum(e[ok] ** 2)) if ok.sum() == len(itr) else float("inf")); nobs.append(int(ok.sum()))
    none = [{"fit": None, "r2": None, "rmse": None}] * len(outs)
    met = lambda Yd, idx: base.metrics(Yd[idx], pred[idx]) if len(idx) > 2 else none
    m_va, m_te = met(Y, iva), met(Y, ite)
    m_va_raw, m_te_raw = (met(Y_raw, iva), met(Y_raw, ite)) if used else (None, None)

    # step responses from the training mean
    H = max(10, int(round(float(req.get("step_horizon") or 1800) / Ts)))
    steps = req.get("steps") or {}
    ubar = U[a0:a1].mean(0)
    base_u = np.tile(ubar, (H, 1))
    base_y = simulate(base_u)
    step_out, gains = [], np.full((len(outs), len(ins)), np.nan)
    for j, n in enumerate(ins):
        s = float(steps.get(n) or 0) or _nice_step(np.ptp(U[a0:a1, j]))
        uu = base_u.copy(); uu[2:, j] += s
        dy = simulate(uu) - base_y
        step_out.append({"input": n, "size": s, "y": [[_r(v) for v in dy[:, i]] for i in range(len(outs))]})
        gains[:, j] = dy[-1] / s
    return {
        "library": lib["name"], "library_id": lib["id"], "structure": st["name"], "structure_id": st["id"],
        "linear": st["linear"], "inputs": ins, "outputs": outs, "Ts": Ts, "params": params,
        "t": [_r(v) for v in grid], "train": tr, "val": va, "test": te,
        "prep": {"filters": {n: f for n, f in filters.items() if n in ins + outs}, "scaling": sc.kind,
                 "scale": sc.describe(ins, outs)},
        "pred": {n: [_r(v) for v in pred[:, i]] for i, n in enumerate(outs)},
        "metrics": {"train": m_tr, "val": m_va, "test": m_te, "val_raw": m_va_raw, "test_raw": m_te_raw},
        "table": res["table"],
        "notes": res.get("notes", []) + ([f"Fitted parameters are in scaled units ({sc.kind}); trends, steps and gains are in engineering units."]
                                         if sc.kind != "none" else []),
        "steps": {"dt": Ts, "n": H, "items": step_out}, "gains": [[_r(v) for v in row] for row in gains],
        "u_ref": ubar.tolist(), "export": res.get("export"), "seconds": round(time.time() - t_start, 2),
        "control_model": export.build(res.get("export"), sc, ins, outs, Ts, U, Y, itr, simulate),
        "controller": {"prediction_horizon": npred, "control_horizon": nctrl, "sample_time_s": Ts},
        "score_data": {"sse": sse, "n": nobs, "k": res.get("k"), "k_total": res.get("k_total"),
                       "k_shared": bool(res.get("k_shared"))},
    }


def _nice_step(span):
    if span <= 0:
        return 1.0
    raw = span / 4
    mag = 10 ** math.floor(math.log10(raw))
    return min((k * mag for k in (1, 2, 2.5, 5, 10)), key=lambda v: abs(v - raw))


def _r(v):
    v = float(v)
    return None if not math.isfinite(v) else round(v, 7)


def run_safely(ds, req, log):
    try:
        return {"ok": True, "result": train(ds, req, log)}
    except FitError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:                                        # library errors: show them, keep the server up
        log(traceback.format_exc(limit=4))
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:400]}"}


# ---------------------------------------------------------------- search over model settings, ranked by AIC / AICc / BIC
DELAY_KEYS = {"theta", "nk", "deadtime"}        # a delay the search picks is one more fitted number per output
MAX_COMBINATIONS = 120


def _penalty(crit, k, n):
    if crit == "BIC":
        return k * math.log(n)
    if crit == "AICc":
        return 2 * k + (2 * k * (k + 1) / (n - k - 1) if n - k - 1 > 0 else float("inf"))
    return 2 * k


def score(sd, crit, extra, target):
    """Information criterion from the training free-run residuals.
    target None: all outputs together (sum of the per-output log-variances, total parameters, all samples);
    target i: that output alone, with the parameters that shape it."""
    if not sd or sd.get("k") is None:
        return None
    sse, n, ks = sd["sse"], sd["n"], [k + extra for k in sd["k"]]
    if any(not math.isfinite(v) or v <= 0 for v in sse) or min(n) < 3:
        return None
    if target is None:
        ktot = sd["k_total"] + extra * (1 if sd.get("k_shared") else len(sse))
        ln = sum(ni * math.log(si / ni) for si, ni in zip(sse, n))
        v = ln + _penalty(crit, ktot, sum(n))
    else:
        v = n[target] * math.log(sse[target] / n[target]) + _penalty(crit, ks[target], n[target])
    return v if math.isfinite(v) else None


def combinations(st, grid):
    keys = [p["key"] for p in st["params"] if p["key"] in grid and p.get("group") == "model"]
    if not keys:
        raise FitError("Tick at least one setting to search.")
    vals = []
    for k in keys:
        v = list(dict.fromkeys(str(x) for x in grid[k]))
        if not v:
            raise FitError(f"Give at least one value to try for '{k}'.")
        vals.append(v)
    combos = [dict(zip(keys, c)) for c in itertools.product(*vals)]
    if len(combos) > MAX_COMBINATIONS:
        raise FitError(f"{len(combos)} combinations is more than {MAX_COMBINATIONS}. Narrow the ranges.")
    return keys, combos


def search(ds, req, log, progress, should_stop):
    """req: a train request plus grid {param: [values]}, criterion AIC|AICc|BIC, target null|output name.
    Fits every combination; progress(row, result) is called after each."""
    lib, st = _structure(req["library"], req["structure"])
    if st.get("planned"):
        raise FitError(f"{st['name']} is not in this prototype yet.")
    crit = req.get("criterion", "AIC")
    if crit not in ("AIC", "AICc", "BIC"):
        raise FitError("Choose AIC, AICc or BIC.")
    keys, combos = combinations(st, req.get("grid") or {})
    tname = req.get("target")
    target = req["outputs"].index(tname) if tname in req.get("outputs", []) else None
    extra = sum(1 for k in keys if k in DELAY_KEYS and len(set(map(str, req["grid"][k]))) > 1)
    log(f"Search: {len(combos)} combinations of {', '.join(keys)}; ranked by {crit} on the training data"
        f"{'' if target is None else ' for ' + tname}.")
    for i, combo in enumerate(combos):
        if should_stop():
            log("Search stopped."); break
        r = dict(req); r["params"] = {**(req.get("params") or {}), **combo}
        label = ", ".join(f"{k}={v}" for k, v in combo.items())
        log(f"Fitting {i + 1} of {len(combos)}: {label}")
        t = time.time()
        row = {"i": i, "settings": combo, "ok": False}
        try:
            res = train(ds, r, lambda m: None)
            sd = res["score_data"]
            row.update(ok=True, k=[k + extra for k in sd["k"]] if sd.get("k") else None,
                       k_total=None if sd.get("k_total") is None else
                       sd["k_total"] + (extra if sd.get("k_shared") else extra * len(sd["k"])),
                       score=score(sd, crit, extra, target),
                       score_out=[score(sd, crit, extra, j) for j in range(len(sd["sse"]))],
                       fit_train=[m["fit"] for m in res["metrics"]["train"]],
                       fit_val=[m["fit"] for m in res["metrics"]["val"]],
                       fit_test=[m["fit"] for m in res["metrics"]["test"]],
                       notes=res.get("notes", []))
        except FitError as e:
            res, row["error"] = None, str(e)
        except Exception as e:
            res, row["error"] = None, f"{type(e).__name__}: {str(e)[:200]}"
        row["seconds"] = round(time.time() - t, 2)
        progress(row, res)
    return {"criterion": crit, "target": tname if target is not None else None, "keys": keys, "total": len(combos)}
