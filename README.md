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

To run one finished controller on a small computer next to the process, without Modeling and its libraries:

```
python run_apc.py --live-only --controller my.controller.json
```

This serves Live control alone. It needs only numpy, SciPy, asyncua, and CasADi or DAQP. It keeps its files in `data/live-only/`
(`--data` changes that), starts Off, and keeps the changes made on it when it restarts. The page has no login: leave it on
localhost or reach it through a tunnel.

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
- **State estimation** (`/estimation`): a linear Kalman filter for a saved model, in three steps. It corrects the model's
  states from the measurements, which an unstable process needs.
  - *Setup*: the model, the library that solves for the gain (SciPy or python-control), and a fixed or varying gain.
  - *Tune*: measurement noise (R), process noise (Q), and an unmeasured disturbance estimated on the inputs, on the outputs or
    not at all, all as standard deviations in engineering units.
  - *Results*: a test on recorded data and one on a simulated process, each with and without the filter, and the Q, R and gain
    matrices. Saved filters are kept in `data/estimators/`.
- **Saving a model:** *Save model* on Modeling's Results step writes a library-neutral model file (JSON) to
  `data/models/`: discrete transfer functions per input–output pair, or a state-space model, in engineering units, with
  the operating point. Every library's model converts, and the conversion is checked against the library's own
  prediction. Hammerstein models are linearised at the training mean. `--data <folder>` puts saved models elsewhere.
- **Simulation testing** (`/simulation`): model predictive control of a saved model, offline, running continuously;
  settings change while it runs.
  - The plant is the same model by default. A different saved model, a gain factor per output, a step disturbance
    and measurement noise are optional, and so is a load added to an input, unseen by the controller.
  - The model state comes from the model alone with an output bias, or from a saved Kalman filter.
  - One move every sample time of the model. Prediction horizon P (steps) and control horizon M (moves); the
    default P covers the slowest step response.
  - Inputs: manipulated variable (MV) in automatic or manual, or disturbance variable (DV). Each has limits, a
    largest move per interval and a move weight (bigger moves less).
  - Outputs (controlled variables, CVs): setpoint, setpoint weight (bigger has more priority, 0 for limits only),
    response time (a first-order reference path to the setpoint) and soft limits.
  - Errors and moves are divided by each variable's range, and the tracking error is averaged over the horizon,
    so the weights compare across units and horizons. An output bias update keeps the loop offset-free.
  - Solved as a quadratic program by qpOASES through CasADi, with DAQP as the backup.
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
  - **Kalman filter:** the filter chosen under *Model state from* runs inside the control loop: it corrects the states at each
    reading, before the moves are solved. *Q, R and live values* shows the matrices, the gain and the current estimates.
  - **Saved controllers:** *Save controller* keeps the whole controller under one name: endpoint, reading rate, model, Kalman
    filter, tags, tuning and setpoints. After a restart the page asks which one to open. It connects, stays Off, and *Start
    controller* shows the start values and then goes through Advisory to closed loop. Kept in `data/controllers/`.
  - Tuning (weights, limits, setpoints, horizons) changes while it runs. Signals and tuning are saved per model in
    `data/live/`.
  - **Controller file:** *Save file* writes the open controller to one JSON file: the endpoint, model, Kalman filter, tags, smoothing,
    tuning and setpoints, with no passwords. *Load file* opens one, always Off, and the go-live checklist starts again. It
    never replaces settings that are already there: if they differ, the model is added next to the old one.
  - **Recording:** while connected every numeric tag is recorded with the process's own timestamps; *Use in Modeling*
    loads it into the Modeling Workbench and *Download CSV* saves it.

## Libraries

| Library | Used for |
|---|---|
| [do-mpc](https://www.do-mpc.com) | FOPDT/SOPDT (first/second order plus dead time) and Hammerstein models fitted by moving horizon estimation; later MPC and estimators |
| [GEKKO](https://gekko.readthedocs.io) | ARX (autoregressive with exogenous input) and FOPDT/SOPDT fits; always run locally (`remote=False`) |
| [SIPPY](https://github.com/CPCLAB-UNIPI/SIPPY) | FIR, ARX, ARMAX, OE, BJ and subspace state space (N4SID, MOESP, CVA) identification |
| [asyncua](https://github.com/FreeOpcUa/opcua-asyncio) | the OPC UA client |

## Checks

`python tests/check_mpc.py data/models/*.json` checks the controller's quadratic program against a plain, slow build of it, and
the backup solver against the main one. `python tests/check_estimator.py` checks the Kalman filter, and
`python tests/check_controllers.py` saving and opening controllers.

## Layout

| Folder | Contents |
|---|---|
| `apc/` | `server.py` (web server and JSON API), `opcua_link.py` (OPC UA client, recording) |
| `apc/control/` | the model file and linear models (`lti.py`), saved models (`store.py`), the controller (`mpc.py`), the simulator (`simulator.py`), live control (`live.py`), the controller file (`deployable.py`), saved controllers (`controllers.py`), the Kalman filter (`estimator.py`, `estimation.py`) |
| `modelling/workbench/` | data loading, the model catalogue, fitting, settings search, one adapter per library in `libs/` |
| `tests/` | checks that run without a process |
| `web/` | the screens (plain HTML, CSS and JavaScript, no build step) |
