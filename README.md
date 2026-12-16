# Advanced process control (APC) tool

A process-agnostic workbench for doing control in Python. It connects to a process through OPC UA (Open Platform
Communications Unified Architecture) and builds model predictive control (MPC) in four stages: **Modeling** and **State estimation** side by side, both
feeding **Simulation testing**, which feeds **Live control** on the process.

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

- **Home** (`/`): the stages and how they connect, each with a short live status.
- **Modeling** (`/modeling`), in three steps:
  - *Setup*: upload a time-series CSV (or use a recording), choose a library, a model structure, and the inputs and outputs.
  - *Prepare*: paint the training, validation and test periods by dragging on the trends (Ctrl+drag adds a period),
    and give the rest of the data to validation, test, both (half each) or neither. Training is one continuous period;
    validation and test may have several. Zero-phase noise filters per variable (centred moving average, forward-backward
    first-order filter, median), shown over the faint raw data; scaling (standardise or range, computed on the training
    period); sample time and model settings.
  - *Results*: the free-run prediction on every period, and the fit on training, validation and test (against the raw
    data too when filters are on).
  A settings search ranks model orders, dead times and other settings by Akaike's information criterion (AIC), its
  small-sample form (AICc) or the Bayesian information criterion (BIC). It never writes to the process.
- **State estimation** (`/estimation`): soft sensors and state estimators. Not built yet.
- **Saving a model:** *Save model* on Modeling's Results step writes a library-neutral model file (JSON) to
  `data/models/`: discrete transfer functions per input–output pair, or a state-space model, in engineering units, with
  the operating point. Every library's model converts, and the conversion is checked against the library's own
  prediction. Hammerstein models are linearised at the training mean. `--data <folder>` puts saved models elsewhere.
- **Simulation testing** (`/simulation`): model predictive control of a saved model, offline, running continuously;
  settings change while it runs.
  - The plant is the same model by default. A different saved model, a gain factor per output, a step disturbance
    and measurement noise are optional.
  - One move every sample time of the model. Prediction horizon P (steps) and control horizon M (moves); the
    default P covers the slowest step response.
  - Inputs: manipulated variable (MV) in automatic or manual, or disturbance variable (DV). Each has limits, a
    largest move per interval and a move weight (bigger moves less).
  - Outputs (controlled variables, CVs): setpoint, setpoint weight (bigger has more priority, 0 for limits only),
    response time (a first-order reference path to the setpoint) and soft limits.
  - Errors and moves are divided by each variable's range, and the tracking error is averaged over the horizon,
    so the weights compare across units and horizons. An output bias update keeps the loop offset-free.
  - Solved as a quadratic program by qpOASES through CasADi, with OSQP and SciPy as fall-backs.
  - Open loop runs step tests by hand. Speeds from real time to as fast as the solver allows. A step-response
    matrix of the model is shown.
- **Live control** (`/live`): the same controller and tuning on the real process, over OPC UA.
  - **Process:** enter an OPC UA endpoint and connect. The tool browses the server; *All tags* lists every variable
    with its description, live value, unit and range, with a Set box for writable ones (the process decides whether to
    accept a write; the flow reactor accepts setpoints only in Remote). If the server has a `ClientHeartbeat` variable,
    the tool writes a counter to it every read and its name to `ClientName`.
  - **Signals:** each manipulated variable (MV) is connected to the setpoint tag it writes, each controlled variable
    (CV) and disturbance variable (DV) to the tag that measures it. Names that match a tag are connected on load.
    A CV can be smoothed by a first-order filter before the controller sees it (time constant in seconds).
  - **Modes:** *Off*; *Advisory* computes and shows the moves and writes nothing; *Closed loop*, reached only from
    Advisory, writes the moves every sample time of process time. A refused write, a lost connection or a bad reading
    drops it back to Advisory, with the reason on screen; it never closes the loop again by itself. If the process has
    a `ClientClosedLoop` tag, it is True while the loop is closed.
  - Tuning (weights, limits, setpoints, horizons) changes while it runs. Signals and tuning are saved per model in
    `data/live/`.
  - **Recording:** while connected every numeric tag is recorded with the process's own timestamps; *Use in Modeling*
    loads it into the Modeling Workbench and *Download CSV* saves it.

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
| `apc/control/` | the model file and linear models (`lti.py`), saved models (`store.py`), the controller (`mpc.py`), the simulator (`simulator.py`), live control (`live.py`) |
| `modelling/workbench/` | data loading, the model catalogue, fitting, settings search, one adapter per library in `libs/` |
| `web/` | the screens (plain HTML, CSS and JavaScript, no build step) |
