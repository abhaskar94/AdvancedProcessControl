"""Start the APC tool: process connection over OPC UA, Modeling Workbench, State estimation.

  python run_apc.py                                   # http://localhost:8820
  python run_apc.py --connect opc.tcp://localhost:4840/flowreactor/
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
args = ap.parse_args()

link = Link()
if args.connect:
    link.connect(args.connect)
httpd = serve(link, args.host, args.port)
print(f"APC tool on http://{'localhost' if args.host == '127.0.0.1' else args.host}:{args.port}", flush=True)
try:
    httpd.serve_forever()
except KeyboardInterrupt:
    link.disconnect()
