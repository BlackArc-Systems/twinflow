# twinflow documentation

![A small factory floor with a lighter glowing copy of itself hovering above it](images/headers/docs-index.webp)

The complete manual. Whether you have never opened twinflow or you are looking up one
config field, start here.

Product direction: [Enterprise roadmap](enterprise-roadmap.md) and its linked
[implementation playbook](enterprise-build-playbook.md) describe the proposed path to
agent-driven manufacturing, front-office, and complex supply-chain decision twins.

For what is available today, start with the [capability and support matrix](enterprise/SUPPORT-MATRIX.md), [quickstart](quickstart.md), [operator runbook](enterprise/README.md), and [CLI/REST/SDK/MCP recipes](enterprise/CLIENT-RECIPES.md). The [agent integration guide](enterprise/AGENT-GUIDE.md) contains the full executable agent workflow; [build status](enterprise/BUILD-STATUS.md) records implementation gates.

## New here? Follow this path

1. [Install locally](install.md) the Python service and web app.
2. Follow the [quickstart](quickstart.md) to load a sample capsule, run an experiment,
   and compare a changed scenario with its baseline.
3. Choose an input path for your work: a [scenario capsule](enterprise/rm-02/USER-GUIDE.md),
   a [process project](how-to/run-a-process-in-the-workspace.md), a [scheduling
   request](enterprise/rm-06/USER-GUIDE.md), or [operational events](enterprise/ERP-INTEGRATION.md).
4. Read [concepts](concepts.md) for the meaning and limits of simulated evidence, then
   use the [operator workspace guide](enterprise/README.md) for routes and boundaries.
5. If an operation fails, start with [troubleshooting](troubleshooting.md). It separates
   current workspace recovery from the legacy floor-model CLI.

## How-to guides

Step-by-step guides in plain words, for planners who are not programmers. Start with the [how-to guides index](how-to/README.md).

1. [Build a twin](how-to/build-a-twin.md): start a new folder from a starter template.
2. [Load your data and economics](how-to/load-data-and-economics.md): enter products, demand, prices and costs.
3. [Check your twin](how-to/check-your-twin.md): find mistakes before you run.
4. [Run your twin](how-to/run-your-twin.md): run a plant and turn on state capture for a job shop.
5. [Test orders](how-to/test-orders.md): run a shop's orders and read the due-date results.
6. [Write a policy](how-to/write-a-policy.md): write your own rule for what to make next.
7. [Write a reward, view, feature or demand](how-to/write-a-reward-view-feature-or-demand.md): change how days are scored, labeled, or drawn.
8. [Race your policies](how-to/race-your-policies.md): test many rules on the same random demand.
9. [Read the Markov map](how-to/read-the-markov-map.md): see how the plant moves between states.
10. [Improve a policy](how-to/improve-a-policy.md): test a new rule against your best one.
11. [Tune everything](how-to/tune-everything.md): learn where the default numbers are set.

For office and floor processes kept as a project folder, read [process-twin.md](process-twin.md)
first, then [Model any process](how-to/model-any-process.md). The [valve cell example](../examples/process-twin/valve-cell/README.md)
shows a machining cell.

## Full reference (look anything up)

**Model & data**
| Doc | Covers |
|---|---|
| [concepts.md](concepts.md) | Mental model, vocabulary, uncertainty, reproducibility |
| [modeling.md](modeling.md) | The complete legacy floor-model `model.yaml` reference, every section and field |
| [data.md](data.md) | Every data contract in and out: plan, event log, inventory, KPI/JSON artifacts |
| [supply-chain.md](supply-chain.md) | Stocks, reorder points, lead time, multi-echelon, inventory KPIs |
| [active-control.md](active-control.md) | Dispatch rules, order release, disruptions (breakdown/absence/rush) |
| [process-twin.md](process-twin.md) | Any business process: config vs state vs what-if, the folder, the three questions, resource kinds, what the numbers mean |
| [glossary.md](glossary.md) | Every term, defined |
| [enterprise/rm-06/SPEC.md](enterprise/rm-06/SPEC.md) | Scheduling problem model v2: model, overrides, objectives, solvers, verifier, contracts |
| [../examples/README.md](../examples/README.md) | Importable floor examples, parameter sweeps, and scenario capsules |

**Using it**
| Doc | Covers |
|---|---|
| [quickstart.md](quickstart.md) | End to end in five minutes |
| [running.md](running.md) | Running the twin, replications, reading the report and every KPI |
| [optimizing.md](optimizing.md) | Sweeps, objectives, costs, optimizers, ML surrogates, inventory optimization |
| [tuning.md](tuning.md) | Variation, calibration against real history, sensitivity, guardrails |
| [cli.md](cli.md) | Every `twinflow` command and flag |
| [frontend.md](frontend.md) | The web UI: every tab and what you do in it |
| [troubleshooting.md](troubleshooting.md) | Problems, causes, fixes |
| [enterprise/SUPPORT-MATRIX.md](enterprise/SUPPORT-MATRIX.md) | Current interface, schema, caller-scope, deployment, and calibration support |
| [enterprise/CLIENT-RECIPES.md](enterprise/CLIENT-RECIPES.md) | Discover, validate, run, recover, and inspect through CLI, REST, SDK, and MCP |

**Extending & integrating**
| Doc | Covers |
|---|---|
| [modules.md](modules.md) | The module surface: objectives, costs, optimizers, models, and how to add your own |
| [adapters.md](adapters.md) | Integration surfaces: ERP/MES connectors, demand, forecasting, plan-vs-actual |
| [api.md](api.md) | The local REST API, endpoints and job polling |
| [flow-policy.md](flow-policy.md) | The scheduling policy: which settings a planner controls and what the engine does with them |
| [demand-forecast.md](demand-forecast.md) | Demand per item and warehouse for coming weeks or months, with the method and its error |
| [architecture.md](architecture.md) | The five-layer design, for developers |

## The shape of the system

![The shape of the system](images/diagram-system.png)

The one rule the whole system rests on: **a new client is data, never code.** You never
write a simulation by hand, you declare what the floor does, and the engine builds the
mechanism.

## Current workspace and supported legacy paths

- **The operator workspace**: import and branch capsules, run and compare experiments,
  review schedules, and validate operational data. Start with the
  [quickstart](quickstart.md) and [operator guide](enterprise/README.md).
- **The CLI and Python SDK**: use capsule, data, scheduling and admin commands, or call
  the workspace API from Python. The older `model.yaml` run/sweep/optimize commands are
  still supported. See the [CLI reference](cli.md), [Python SDK guide](how-to/use-the-python-sdk.md),
  and [API reference](api.md).
- **The web UI**: use the current workspace screens documented in [frontend.md](frontend.md).
  The former floor-map tabs are retired; old `?view=legacy` URLs redirect to Runs or Sweeps.
