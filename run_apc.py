"""Start the APC tool: process connection over OPC UA, Modeling Workbench, State estimation.

  python run_apc.py                                   # http://localhost:8820
  python run_apc.py --connect opc.tcp://localhost:4840/flowreactor/
  python run_apc.py --data D:/apc-data                # where saved models are kept (default: ./data)
"""
import argparse
import os
import sys
import warnings

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_DIR)
warnings.filterwarnings("ignore", message=".*(ONNX|PyTorch|opcua).*")   # do-mpc's optional extras
from apc.opcua_link import Link     # noqa: E402
from apc.server import serve        # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=8820)
ap.add_argument("--connect", default="", help="OPC UA endpoint to connect to at start")
ap.add_argument("--data", default="", help="folder for saved models (default: data/ next to this file)")
args = ap.parse_args()
if args.data:
    from apc.control import store
    store.DIR = os.path.join(os.path.abspath(args.data), "models")

from apc.control import store                                   # noqa: E402
from modelling.workbench import service                          # noqa: E402
session = os.path.join(os.path.dirname(store.DIR), "session")
link = Link()
link.rec_path = os.path.join(session, "recording.csv")
n_rec = link.preload()
restored = service.restore_session()
if n_rec or restored:
    print(f"Restored: {n_rec} recorded rows{', the Modeling session' if restored else ''}.", flush=True)
if args.connect:
    link.connect(args.connect)
# reopen what was open: Simulation testing's model (paused, with its run) and Live control's model (Off)
from apc.control import live, simulator                          # noqa: E402
for name, mid, opener in (("Simulation testing", simulator.last_model(), lambda m: simulator.load(m)),
                          ("Live control", live.last_model(), lambda m: live.load(link, m))):
    if mid:
        try:
            opener(mid)
        except Exception as e:                                   # a missing or changed model: open nothing
            print(f"{name}: could not reopen {mid}: {e}", flush=True)
httpd = serve(link, args.host, args.port)
print(f"APC tool on http://{'localhost' if args.host == '127.0.0.1' else args.host}:{args.port}", flush=True)
try:
    httpd.serve_forever()
except KeyboardInterrupt:
    link.disconnect()
