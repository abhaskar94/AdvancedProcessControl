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

link = Link()
if args.connect:
    link.connect(args.connect)
httpd = serve(link, args.host, args.port)
print(f"APC tool on http://{'localhost' if args.host == '127.0.0.1' else args.host}:{args.port}", flush=True)
try:
    httpd.serve_forever()
except KeyboardInterrupt:
    link.disconnect()
