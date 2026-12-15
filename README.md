# Advanced process control (APC) tool

A process-agnostic workbench for doing control in Python. It connects to a process through OPC UA (Open Platform
Communications Unified Architecture), records what it reads, builds control models with several libraries, and will build
state estimators and deploy model predictive control (MPC).

The first process it was built against is the simulated flow reactor in
[DigitalTwinExperiments](https://github.com/abhaskar94/DigitalTwinExperiments) (`FlowReactorControl`), which runs its own
operator screens and an OPC UA server. The two run as separate programs and talk only over OPC UA.

## Run it

Needs Python 3 (`pip install -r requirements.txt`).

```
python run_apc.py                                                     # http://localhost:8820
python run_apc.py --connect opc.tcp://localhost:4840/flowreactor/     # and connect at start
```

## The screens

- **Home** (`/`): the three sections with a short live status.
- **Process** (`/process`): enter an OPC UA endpoint and connect. The tool browses the server and lists every variable with
  its description, live value, unit, range and timestamp, grouped by folder. Writable tags get a Set box; the process decides
  whether to accept a write (the flow reactor accepts setpoints only in Remote). While connected every numeric tag is
  recorded with the process's own timestamps; **Use in Modeling** loads the recording into the Modeling Workbench, and
  **Download CSV** saves it. If the server has a `ClientHeartbeat` variable, the tool writes a counter to it every read and
  its name to `ClientName`, so the process knows a client is alive.
- **Modeling Workbench** (`/modeling`): upload a time-series CSV (or use a recording), choose a library, a model structure,
  inputs and outputs, fit on a training period and compare the free-run prediction with a held-out validation period. A
  settings search ranks model orders, dead times and other settings by Akaike's information criterion (AIC), its
  small-sample form (AICc) or the Bayesian information criterion (BIC). It never writes to the process.
- **State estimation** (`/estimation`): soft sensors and state estimators, not built yet.

## Libraries

| Library | Used for |
|---|---|
| [do-mpc](https://www.do-mpc.com) | FOPDT/SOPDT (first/second order plus dead time) and Hammerstein models fitted by moving horizon estimation; later MPC and estimators |
| [GEKKO](https://gekko.readthedocs.io) | ARX (autoregressive with exogenous input) and FOPDT/SOPDT fits; always run locally (`remote=False`) |
| [SIPPY](https://github.com/CPCLAB-UNIPI/SIPPY) | FIR, ARX, ARMAX, OE, BJ and subspace state space (N4SID, MOESP, CVA) identification |
| [asyncua](https://github.com/FreeOpcUa/opcua-asyncio) | the OPC UA client |

## Layout

| Folder | Contents |
|---|---|
| `apc/` | `server.py` (web server and JSON API), `opcua_link.py` (OPC UA client, recording) |
| `modelling/workbench/` | data loading, the model catalogue, fitting, settings search, one adapter per library in `libs/` |
| `web/` | the screens (plain HTML, CSS and JavaScript, no build step) |
