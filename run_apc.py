"""Start the APC tool: Modeling Workbench, State estimation, Simulation testing and Live control over OPC UA.

  python run_apc.py                                   # http://localhost:8820
  python run_apc.py --connect opc.tcp://localhost:4840/flowreactor/
  python run_apc.py --data D:/apc-data                # where saved models are kept (default: ./data)

Only Live control, with one controller, without loading Modeling or its libraries (for a small computer next to the
process, such as a Raspberry Pi):

  python run_apc.py --live-only --controller my.controller.json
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
ap.add_argument("--data", default="", help="folder for saved models (default: data/ next to this file; data/live-only/ with --live-only)")
ap.add_argument("--live-only", action="store_true", help="only Live control: no Modeling, State estimation or Simulation testing")
ap.add_argument("--controller", default="", help="controller file to open at start, Off (needs --live-only)")
args = ap.parse_args()
if args.controller and not args.live_only:
    ap.error("--controller needs --live-only. In the full tool, load the file on the Live control page.")

from apc.control import live, store                             # noqa: E402
if args.data or args.live_only:                                 # its own folder: two running tools never share files
    store.DIR = os.path.join(os.path.abspath(args.data or os.path.join(PROJECT_DIR, "data", "live-only")), "models")
live.LIVE_ONLY = args.live_only
link = Link()
link.rec_path = os.path.join(os.path.dirname(store.DIR), "session", "recording.csv")
link.load_settings()
n_rec, restored = link.preload(), False
to_open = [("Live control", live.last_model(), lambda m: live.load(link, m))]
if not args.live_only:
    from apc.control import simulator
    from modelling.workbench import service
    restored = service.restore_session()
    to_open.insert(0, ("Simulation testing", simulator.last_model(), lambda m: simulator.load(m)))
if n_rec or restored:
    print(f"Restored: {n_rec} recorded rows{', the Modeling session' if restored else ''}.", flush=True)
if args.controller:
    from apc.control import deployable
    try:
        r = deployable.load_path(link, args.controller)
    except (OSError, ValueError) as e:
        sys.exit(f"{args.controller}: {e}")
    print(f"Controller: {r['name']} (Off), for {r['endpoint'] or 'no saved process'}.", flush=True)
    to_open = []
if args.connect:
    link.connect(args.connect)
# reopen what was open: Simulation testing's model (paused, with its run) and Live control's model (Off)
for name, mid, opener in to_open:
    if mid:
        try:
            opener(mid)
        except Exception as e:                                   # a missing or changed model: open nothing
            print(f"{name}: could not reopen {mid}: {e}", flush=True)
httpd = serve(link, args.host, args.port, args.live_only)
print(f"APC tool{' (Live control only)' if args.live_only else ''} on "
      f"http://{'localhost' if args.host == '127.0.0.1' else args.host}:{args.port}", flush=True)
try:
    httpd.serve_forever()
except KeyboardInterrupt:
    link.disconnect()
