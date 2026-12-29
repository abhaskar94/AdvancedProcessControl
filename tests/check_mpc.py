"""Checks of the controller: its quadratic program, and the solvers against each other.

  python tests/check_mpc.py                    # made-up plants
  python tests/check_mpc.py data/models/*.json # and saved models

For each plant it solves many random situations (states, setpoints, limits, disturbances) and checks that
  * the problem is the one an independent, plain loop-by-loop build gives (tests/reference_qp.py);
  * DAQP, the backup solver, finds the same moves as qpOASES, or better ones (a lower cost);
  * every move respects the MV limits and the largest move.
"""
import glob
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from apc.control.lti import FORMAT, LinearModel      # noqa: E402
from apc.control.mpc import QP, LinearMPC            # noqa: E402
from tests.reference_qp import reference_qp          # noqa: E402


def plant(ny, nu, seed=0, Ts=15.0):
    """First-order plus dead time pairs with random gains, time constants and delays."""
    r = np.random.default_rng(seed)
    tf = []
    for _ in range(ny):
        row = []
        for _ in range(nu):
            a, k, d = np.exp(-Ts / r.uniform(100, 500)), r.uniform(-2, 2), int(r.integers(0, 6))
            row.append({"b": [0.0] * (d + 1) + [k * (1 - a)], "a": [1.0, -a]})
        tf.append(row)
    return {"format": FORMAT, "kind": "tf", "Ts": Ts, "tf": tf, "u_op": [50.0] * nu, "y_op": [10.0] * ny,
            "name": f"made-up {ny}x{nu}",
            "inputs": [{"name": f"u{j}", "lo": 40, "hi": 60} for j in range(nu)],
            "outputs": [{"name": f"y{i}", "lo": 0, "hi": 20} for i in range(ny)]}


def situation(m, r, P, M):
    ny, nu = len(m.outputs), len(m.inputs)
    su = np.array([max(v["hi"] - v["lo"], 1e-6) if v.get("lo") is not None else 1.0 for v in m.d["inputs"]])
    sy = np.array([max(v["hi"] - v["lo"], 1e-6) if v.get("lo") is not None else 1.0 for v in m.d["outputs"]])
    u = m.u_op + r.uniform(-0.6, 0.6, nu) * su                       # some start outside their limits
    x = m.steady_state(m.u_op + r.uniform(-0.4, 0.4, nu) * su)
    y = m.output(x, u) + r.uniform(-0.1, 0.1, ny) * sy
    mvs = [{"role": "mv", "auto": True, "lo": m.u_op[j] - 0.5 * su[j], "hi": m.u_op[j] + 0.5 * su[j],
            "dmax": None if r.random() < 0.2 else 0.1 * su[j], "wmove": float(r.choice([0.1, 1, 3])), "span": su[j]} for j in range(nu)]
    if nu > 1 and r.random() < 0.3:
        mvs[int(r.integers(nu))]["role"] = "dv"
    cvs = [{"sp": None if r.random() < 0.1 else y[c] + r.uniform(-0.3, 0.3) * sy[c], "wsp": float(r.choice([0, 1, 5])),
            "tau": float(r.choice([0, 60])), "lo": y[c] - 0.1 * sy[c] if r.random() < 0.5 else None,
            "hi": y[c] + 0.05 * sy[c] if r.random() < 0.5 else None, "span": sy[c]} for c in range(ny)]
    return x, u, y, {"P": P, "M": M, "mvs": mvs, "cvs": cvs}


class Spy(QP):
    """Keeps the problem it is given."""
    def solve(self, *qp):
        self.seen = qp
        z, ok = super().solve(*qp)
        self.cost = 0.5 * z @ qp[0] @ z + qp[1] @ z
        return z, ok


def run(d, P, M, n=40):
    m = LinearModel(d)
    mpc, backup = LinearMPC(m), LinearMPC(m)
    mpc.qp, backup.qp = Spy(), Spy()
    backup.qp.failed.add("qpoases")
    r = np.random.default_rng(1)
    build = moves = 0.0
    failed = rescued = better = 0
    for _ in range(n):
        x, u, y, cfg = situation(m, r, P, M)
        a, b = mpc.solve(x, u, y, cfg), backup.solve(x, u, y, cfg)
        rescued += mpc.qp.name == "daqp"                              # qpOASES loaded but failed on this one
        assert backup.qp.name == "daqp", f"backup used {backup.qp.name}"
        ref = reference_qp(m, x, u, y, cfg)
        for got, want in zip(mpc.qp.seen, ref):
            fin = np.isfinite(want)
            assert got.shape == want.shape and np.array_equal(fin, np.isfinite(got)), "the problem has another shape or other limits"
            if fin.any():
                build = max(build, float(np.abs(got[fin] - want[fin]).max() / max(1.0, np.abs(want[fin]).max())))
        if not (a["ok"] and b["ok"]):
            failed += 1
            continue
        span = np.array([v["span"] for v in cfg["mvs"]])
        gap = float(np.abs((a["du"] - b["du"]) / span).max())
        if gap > 1e-4 and backup.qp.cost < mpc.qp.cost:              # qpOASES stopped short of the best moves
            better += 1
        else:
            moves = max(moves, gap)
        for res in (a, b):
            for j, mv in enumerate(cfg["mvs"]):
                if mv["role"] == "mv" and mv["dmax"]:
                    assert abs(res["du"][j]) <= mv["dmax"] * (1 + 1e-6)
                if mv["role"] == "mv" and mv["lo"] <= u[j] <= mv["hi"]:
                    assert mv["lo"] - 1e-6 * span[j] <= u[j] + res["du"][j] <= mv["hi"] + 1e-6 * span[j]
    ok = build < 1e-8 and moves < 1e-4 and failed == 0
    print(f"{'PASS' if ok else 'FAIL'}  {d.get('name') or d.get('id')}, P {P}, M {M}: problem differs by {build:.1e}, "
          f"DAQP and qpOASES moves differ by {moves:.1e} of the range, {failed} of {n} not solved"
          + (f", {rescued} solved by DAQP after qpOASES failed" if rescued else "")
          + (f", {better} with better moves from DAQP" if better else ""))
    return ok


if __name__ == "__main__":
    good = [run(plant(1, 1), 40, 5), run(plant(2, 2), 96, 20), run(plant(3, 3), 100, 10), run(plant(5, 5, seed=3), 150, 15, 15)]
    for pattern in sys.argv[1:]:
        for f in sorted(glob.glob(pattern)):
            good.append(run(json.load(open(f, encoding="utf-8")), 96, 20))
    print("All checks passed." if all(good) else "Some checks FAILED.")
    sys.exit(not all(good))
