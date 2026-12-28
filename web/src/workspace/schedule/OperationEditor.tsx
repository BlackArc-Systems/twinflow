import { useMemo, useState } from "react";
import {
  operationRows,
  updateOperation,
  type ScheduleInput,
  type Assignment,
} from "./model";

export function OperationEditor({
  doc,
  edit,
  assignments,
}: {
  doc: ScheduleInput;
  edit: (value: string) => void;
  assignments: Assignment[];
}) {
  const [filter, setFilter] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const [onlySelected, setOnlySelected] = useState(false);
  const [active, setActive] = useState("");
  const rows = useMemo(() => operationRows(doc), [doc]);
  const selected = new Set(chosen);
  const visible = rows.filter(
    ({ job, op }) =>
      (!onlySelected || selected.has(op.id)) &&
      [
        job.id,
        op.id,
        op.work_center_id,
        ...op.options.map((x) => x.machine_id),
      ].some((s) => s.toLowerCase().includes(filter.trim().toLowerCase())),
  );
  const row = visible.find((x) => x.op.id === active) ?? visible[0];
  const placed = new Map(assignments.map((x) => [x.operation_id, x]));
  const zone = doc.profile?.frozen_zone;
  return (
    <div className="ws-operation-editor">
      <div className="ws-plan-tools">
        <label className="ws-field">
          Find order, operation or machine
          <input
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </label>
        <label>
          <input
            type="checkbox"
            checked={onlySelected}
            onChange={(e) => setOnlySelected(e.target.checked)}
          />{" "}
          Selected only ({selected.size})
        </label>
        <button
          className="ws-linkbtn"
          onClick={() => {
            setFilter("");
            setChosen([]);
            setOnlySelected(false);
          }}
        >
          Reset filters
        </button>
      </div>
      <p>
        {doc.problem.id} · {doc.problem.jobs.length} orders ·{" "}
        {doc.problem.machines.length} machines · All times in seconds on the
        problem clock. Now {doc.problem.now ?? 0}.
      </p>
      {zone && (
        <p>
          Frozen zone before {zone.until} s · tolerance ±{zone.tolerance} s.
          Check solver releases before relying on a revised plan.
        </p>
      )}
      {!!doc.overrides?.length && (
        <p>
          {doc.overrides.length} overrides may supersede these inputs. Check
          Advanced before solving.
        </p>
      )}
      <div className="ws-plan-grid">
        <div
          className="ws-plan-scroll"
          role="region"
          tabIndex={0}
          aria-label="Scheduled work"
        >
          <table aria-label="Order operations">
            <thead>
              <tr>
                <th scope="col">Select</th>
                <th scope="col">Order</th>
                <th scope="col">Operation</th>
                <th scope="col">Due</th>
                <th scope="col">Machine</th>
                <th scope="col">Start</th>
                <th scope="col">End</th>
              </tr>
            </thead>
            <tbody>
              {visible.map(({ job, op, locked }) => {
                const assignment = placed.get(op.id);
                return (
                  <tr key={op.id} data-current={op === row?.op}>
                    <td>
                      <input
                        aria-label={"Select " + op.id}
                        type="checkbox"
                        checked={selected.has(op.id)}
                        onChange={(e) =>
                          setChosen(
                            e.target.checked
                              ? [...chosen, op.id]
                              : chosen.filter((x) => x !== op.id),
                          )
                        }
                      />
                    </td>
                    <td>{job.id}</td>
                    <th scope="row">
                      <button
                        className="ws-linkbtn"
                        aria-pressed={op === row?.op}
                        onClick={() => setActive(op.id)}
                      >
                        {op.id}
                      </button>
                      {locked && <small> · {locked}</small>}
                    </th>
                    <td>{job.due ?? "—"}</td>
                    <td>
                      {assignment?.machine_id ??
                        op.pin?.machine_id ??
                        "Unassigned"}
                    </td>
                    <td>{assignment?.start ?? "—"}</td>
                    <td>{assignment?.end ?? "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {!visible.length && <p>No operations match these filters.</p>}
        </div>
        {row && (
          <Inspector
            key={row.op.id}
            row={row}
            doc={doc}
            edit={edit}
            orderLocked={rows.some((r) => r.j === row.j && r.locked)}
            assignment={placed.get(row.op.id)}
          />
        )}
      </div>
    </div>
  );
}

function Inspector({
  row,
  doc,
  edit,
  orderLocked,
  assignment,
}: {
  row: ReturnType<typeof operationRows>[number];
  doc: ScheduleInput;
  edit: (value: string) => void;
  orderLocked: boolean;
  assignment?: Assignment;
}) {
  const { job, op, frozen, locked } = row;
  const conflict =
    job.due != null && job.due < Math.max(job.release ?? 0, op.ready_time ?? 0);
  const resources = new Map(
    doc.problem.machines.map((machine) => [machine.id, machine]),
  );
  return (
    <section className="ws-plan-inspector" aria-label="Operation details">
      <h3>
        {job.id} · {op.id}
      </h3>
      <p>
        {op.work_center_id} · {op.quantity} units
      </p>
      {locked && (
        <p>
          {locked}
          {frozen && " on " + frozen.machine_id + " at " + frozen.start + " s"}.
          Editing is disabled.
        </p>
      )}
      {!locked && orderLocked && (
        <p>Another operation locks this order’s dates.</p>
      )}
      <div className="ws-plan-times">
        <label className="ws-field">
          Release (s)
          <input
            type="number"
            step="any"
            disabled={orderLocked}
            value={job.release ?? 0}
            onChange={(e) =>
              edit(updateOperation(doc, row, "release", e.target.value || "0"))
            }
          />
        </label>
        <label className="ws-field">
          Due (s)
          <input
            type="number"
            step="any"
            disabled={orderLocked}
            value={job.due ?? ""}
            onChange={(e) =>
              edit(updateOperation(doc, row, "due", e.target.value))
            }
          />
        </label>
        <label className="ws-field">
          Ready (s)
          <input
            type="number"
            step="any"
            disabled={!!locked}
            value={op.ready_time ?? 0}
            onChange={(e) =>
              edit(
                updateOperation(doc, row, "ready_time", e.target.value || "0"),
              )
            }
          />
        </label>
      </div>
      {conflict && (
        <p role="alert">
          Due before release or readiness. The order cannot finish on time with
          these inputs.
        </p>
      )}
      <label className="ws-field">
        Pin to qualified machine
        <select
          disabled={!!locked}
          value={op.pin?.machine_id ?? ""}
          onChange={(e) =>
            edit(updateOperation(doc, row, "machine", e.target.value))
          }
        >
          <option value="">Solver chooses</option>
          {op.options.map((opt) => (
            <option key={opt.machine_id} value={opt.machine_id}>
              {opt.machine_id}
            </option>
          ))}
        </select>
      </label>
      <p>
        Predecessors ·{" "}
        {op.predecessors
          ?.map(
            (x) => x.operation_id + (x.min_lag ? " + " + x.min_lag + " s" : ""),
          )
          .join(", ") || "None"}
      </p>
      {!!op.operator_needs?.length && (
        <p>
          Operators ·{" "}
          {op.operator_needs
            .map((x) => x.quantity + " × " + x.pool_id + " (" + x.phase + ")")
            .join(", ")}
        </p>
      )}
      <ul>
        {op.options.map((opt) => {
          const resource = resources.get(opt.machine_id);
          return (
            <li key={opt.machine_id}>
              {opt.machine_id} ·{" "}
              {opt.fixed_seconds + opt.unit_seconds * op.quantity} s processing
              ·{" "}
              {resource
                ? "available from " +
                  (resource.state?.available_from ?? 0) +
                  " s"
                : "resource absent"}
              {resource?.calendar_id && " · calendar " + resource.calendar_id}
            </li>
          );
        })}
      </ul>
      {assignment && (
        <p>
          Assigned to {assignment.machine_id} · {assignment.start}–
          {assignment.end} s
          {job.due != null && assignment.end > job.due ? " · past due" : ""}
        </p>
      )}
    </section>
  );
}
