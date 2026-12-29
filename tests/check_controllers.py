"""Checks saved controllers: save, open on an empty computer, spot changes, never lose unsaved settings, delete.

Runs on a made-up model in a temporary folder, without a process.   python tests/check_controllers.py"""
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from apc.control import controllers as C          # noqa: E402
from apc.control import live as L                 # noqa: E402
from apc.control import store                     # noqa: E402

bad = 0


def say(ok, text):
    global bad
    bad += not ok
    print("PASS " if ok else "FAIL ", text)


def refused(f, *a):
    try:
        f(*a)
    except ValueError:
        return True
    return False


class Link:
    """Stands in for the OPC UA client."""
    def __init__(self):
        self.tags, self.values, self.status, self.endpoint, self.poll_s = [], {}, "disconnected", "", 1.0
        self.lock = threading.RLock()

    def set_poll(self, s):
        self.poll_s = s

    def connect(self, endpoint):
        self.endpoint, self.status = endpoint, "connecting"


MODEL = {"format": "apc-model/1", "Ts": 0.05, "kind": "tf", "inputs": [{"name": "u", "lo": -1.0, "hi": 1.0}],
         "outputs": [{"name": "y", "lo": -9.0, "hi": 9.0}], "u_op": [0.0], "y_op": [0.0],
         "tf": [[{"b": [0.0, 0.12, 0.0], "a": [1.0, -1.99, 0.97]}]]}
URL = "opc.tcp://localhost:4999/made-up/"

with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
    store.DIR = os.path.join(one, "models")
    link = Link()
    link.endpoint, link.poll_s = URL, 0.01
    L.load(link, store.save(MODEL, "Made up")["id"])
    live = L.current()
    live.cfg["track"] = False
    live.cfg["cvs"][0]["sp"], live.cfg["mvs"][0]["wmove"] = 2.5, 0.03
    live.guide.update(tuning=True, signals=True)
    cid = C.save(live, "First")["id"]
    say(C.state(live)["controller"] == {"id": cid, "name": "First", "changed": False}, "saved, and shown as the open one")
    say(refused(C.save, live, "First") and refused(C.save, live, " "), "a second one with the same name, or no name, is refused")
    live.cfg["mvs"][0]["wmove"] = 0.5
    say(C.state(live)["controller"]["changed"], "a changed setting shows")
    L.save_cfg(live)
    say("ask" in C.open_(link, cid), "opening asks before it replaces settings that are not saved")
    say(C.open_(link, cid, True)["ok"] and L.current().cfg["mvs"][0]["wmove"] == 0.03, "and replaces them once confirmed")
    text = open(C._path(cid), encoding="utf-8").read()

    # a computer that has only the controller's file, after a restart
    store.DIR = os.path.join(two, "models")
    os.makedirs(C._dir())
    C._cache["key"] = None
    L.forget()
    with open(C._path(cid), "w", encoding="utf-8") as f:
        f.write(text)
    link = Link()
    r = C.open_(link, cid)
    live = L.current()
    say(r["ok"] and live.mode == "off", "opens on an empty computer, Off")
    say(live.cfg["cvs"][0]["sp"] == 2.5 and live.cfg["mvs"][0]["wmove"] == 0.03 and live.cfg["track"] is False, "with its setpoint and tuning")
    say(link.endpoint == URL and link.poll_s == 0.01, "and connects to its process at its reading rate")
    say(live.guide["tuning"] and live.guide["signals"] and not live.guide["start"], "start values still have to be confirmed")
    say(not C.state(live)["controller"]["changed"], "nothing shows as changed")
    C.open_(link, cid)
    say(len(store.listing()) == 1, "opening it again adds no second model")
    live = L.current()
    live.mode = "closed"
    say(refused(C.open_, link, cid), "refused while a controller runs")
    live.mode = "off"
    say(refused(C.open_, link, "../x"), "a made-up id is refused")
    C.delete(cid)
    say(C.listing() == [] and refused(C.open_, link, cid), "deleted")

print("All checks passed." if not bad else f"{bad} checks failed.")
sys.exit(bool(bad))
