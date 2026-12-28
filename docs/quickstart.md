# Quick start

![An empty floor plate, a start lever, a short conveyor and a running machine](images/headers/quickstart.webp)

Start the current local operator workspace with a bundled scenario, run it, then compare
the baseline with a changed version. This quickstart uses a scenario capsule: one file
that carries the model, snapshot and assumptions together.

## 1. Install the local service and web app

From the repository root, use a Python 3.11+ environment. For a checkout, the editable
install below makes the local source available to the CLI and service. It includes the
development tools as well as the local API extras.

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[api,dev]"
```

In terminal 1, start the API:

```bash
python -m twinflow.service.serve --host 127.0.0.1 --port 8000 \
  --models-root examples --workspace-root .twinflow-workspace
```

In terminal 2, start the web app:

```bash
cd web
npm ci
npm run dev
```

Open the local URL Vite prints. The workspace is local and uses one dedicated trusted
workspace directory. It is not a hosted multi-tenant deployment; see the [operating
boundary](enterprise/README.md#provenance-and-trust-boundary).

## 2. Load a bundled scenario

In **Scenario library**, select one of the included example cards. Or choose **Import
scenario** and select `examples/spring/spring.twin.yaml`. A capsule is a
`.twin.yaml` or `.twin.json` file. A bare `model.yaml` is a legacy floor model and must
be converted before it can be imported as a capsule. See [which input to
use](#choose-the-right-input).

Open the loaded scenario and review **Overview**, **Process map**, and **Scenario
source**. The Overview includes the declared assumptions, embedded snapshot, and
replication control. Check those inputs and the simulation scope before using a result.
These examples are synthetic and have not been calibrated against a customer operation.

## 3. Run and compare

Choose **Run experiment**, set a small positive replication count and a seed, then start
the run. Open **Results** to read the outcomes and intervals, and **Evidence** to inspect
the retained evidence. To compare a changed version with its baseline:

1. Return to the scenario and choose **Branch**.
2. Change one assumption and create the validated child scenario.
3. Run the child with the same replication count and seed.
4. In the experiment view, choose the baseline and candidate, then select **Compare**.

The comparison can be reopened from its page URL by someone using the same workspace.
Read the candidate-minus-baseline result together with its assumptions, outcome status,
and scope. A simulated result is evidence under the supplied model; it is not a
production commitment.

## Choose the right input

Twinflow has separate entry paths for separate data:

| You have | Use | Start here |
|---|---|---|
| A complete model, snapshot and assumptions in one file | Scenario capsule | **Scenario library → Import scenario**, or [open a sample](../examples/capsules/README.md) |
| A process project folder with `twin.yaml`, `process.json` and optional state/data files | Process project | **Projects → New project**; follow [Run a process in the workspace](how-to/run-a-process-in-the-workspace.md) |
| A finite-capacity assignment problem in the published JSON schema | Scheduling dataset | **Scheduling → Load example** or [the scheduling guide](enterprise/rm-06/USER-GUIDE.md) |
| Timestamped ERP/MES observations | Operational events | **Operational data → Import events**, then validate and build a snapshot; see [ERP integration](enterprise/ERP-INTEGRATION.md) |

These paths are related but not interchangeable. A scenario capsule is an executable
simulation input. A process project represents one office or floor process. A scheduling
request describes finite operations and constraints. Operational events are observations
that need validation and reconciliation before they can inform a snapshot.

## Next

- [Operator workspace guide](enterprise/README.md)
- [How to run a process project](how-to/run-a-process-in-the-workspace.md)
- [Schedule a finite-capacity problem](enterprise/rm-06/USER-GUIDE.md)
- [Troubleshooting](troubleshooting.md)
- [CLI reference](cli.md) · [API reference](api.md)

## Legacy floor-model path

The original `model.yaml` and `plan.csv` workflow remains supported through the legacy
CLI commands. Validate and run it from the repository root:

```bash
twinflow validate examples/cnc-shop/model.yaml
twinflow run examples/cnc-shop/model.yaml \
  --plan examples/cnc-shop/plan.csv --reps 30
```

Open the printed `report.html` file to inspect that run. For sweeps and the legacy
browser views, use the commands in the [CLI reference](cli.md); the current workspace
does not provide the old floor-map/run/sweep tabs.
