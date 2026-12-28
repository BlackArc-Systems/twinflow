// Editable subset of SolveRequest 2.0. Changes are applied to the parsed
// document so untouched calendars, profiles, operators and overrides survive.
type Pin = {
  machine_id?: string | null;
  earliest_start?: number | null;
  latest_start?: number | null;
};
type Operation = {
  id: string;
  work_center_id: string;
  quantity: number;
  ready_time?: number;
  options: {
    machine_id: string;
    fixed_seconds: number;
    unit_seconds: number;
  }[];
  predecessors?: { operation_id: string; min_lag?: number }[];
  operator_needs?: { pool_id: string; quantity: number; phase: string }[];
  pin?: Pin | null;
  status?: { state: string };
};
type Job = {
  id: string;
  release?: number;
  due?: number | null;
  status?: string;
  operations: Operation[];
};
type Machine = {
  id: string;
  calendar_id?: string | null;
  state?: { available_from?: number };
};
export type ScheduleInput = {
  schema_version: "2.0";
  problem: { id: string; now?: number; jobs: Job[]; machines: Machine[] };
  profile?: { frozen_zone?: { until: number; tolerance: number } | null };
  previous_plan?: {
    assignments: { operation_id: string; start: number; machine_id: string }[];
  } | null;
  overrides?: unknown[];
};
type Issue = { code: string; path: string; message: string };
export type Assignment = {
  operation_id: string;
  machine_id: string;
  start: number;
  setup_end?: number;
  end: number;
};
export type ScheduleResult = {
  verified: boolean;
  issues?: Issue[];
  released_from_frozen?: string[];
  held_job_ids?: string[];
  objective_values?: Record<string, number>;
  schedule: {
    status: string;
    assignments: Assignment[];
    issues?: Issue[];
    best_bound?: number | null;
    primary_value?: number | null;
  };
};

export function readProblem(text: string): ScheduleInput | null {
  try {
    const doc: ScheduleInput = JSON.parse(text);
    if (
      doc.schema_version !== "2.0" ||
      typeof doc.problem?.id !== "string" ||
      !doc.problem.machines.every((m) => typeof m.id === "string") ||
      !doc.problem.jobs.every(
        (job) =>
          typeof job.id === "string" &&
          job.operations.every(
            (op) =>
              typeof op.id === "string" &&
              typeof op.work_center_id === "string" &&
              typeof op.quantity === "number" &&
              op.options.every(
                (option) => typeof option.machine_id === "string",
              ) &&
              (op.predecessors ?? []).every(
                (p) => typeof p.operation_id === "string",
              ) &&
              (op.operator_needs ?? []).every(
                (n) => typeof n.pool_id === "string",
              ),
          ),
      ) ||
      !(doc.previous_plan?.assignments ?? []).every(
        (a) => typeof a.operation_id === "string",
      )
    )
      return null;
    return doc;
  } catch {
    return null;
  }
}

export function operationRows(doc: ScheduleInput) {
  const zone = doc.profile?.frozen_zone;
  const previous = new Map(
    doc.previous_plan?.assignments.map((a) => [a.operation_id, a]),
  );
  return doc.problem.jobs.flatMap((job, j) =>
    job.operations.map((op, i) => {
      const last = previous.get(op.id);
      const frozen = zone && last && last.start < zone.until ? last : undefined;
      const locked = frozen
        ? "Frozen"
        : job.status && job.status !== "open"
          ? job.status
          : op.status && op.status.state !== "pending"
            ? op.status.state
            : "";
      return { job, op, j, i, frozen, locked };
    }),
  );
}
export type OperationRow = ReturnType<typeof operationRows>[number];

export function updateOperation(
  doc: ScheduleInput,
  row: OperationRow,
  key: "machine" | "due" | "release" | "ready_time",
  value: string,
) {
  if (
    row.locked ||
    ((key === "due" || key === "release") &&
      operationRows(doc).some((x) => x.j === row.j && x.locked))
  )
    throw new Error("Locked work cannot be edited here.");
  const changed = structuredClone(doc);
  const job = changed.problem.jobs[row.j];
  const operation = job.operations[row.i];
  if (key === "machine") {
    if (value && !operation.options.some((o) => o.machine_id === value))
      throw new Error("Choose a qualified resource.");
    operation.pin = { ...operation.pin, machine_id: value || null };
    if (Object.values(operation.pin).every((v) => v == null))
      operation.pin = null;
  } else if (key === "due" && value === "") job.due = null;
  else {
    const number = Number(value);
    if (!value || !Number.isFinite(number))
      throw new Error("Enter a time in seconds.");
    if (key === "ready_time") operation.ready_time = number;
    else job[key] = number;
  }
  return JSON.stringify(changed, null, 2);
}

export function assignmentCsv(rows: Assignment[], id: string) {
  return (
    "operation,resource,start,end,schedule_id\n" +
    rows
      .map((row) =>
        [row.operation_id, row.machine_id, row.start, row.end, id]
          .map((value) => `"${String(value).replace(/"/g, '""')}"`)
          .join(","),
      )
      .join("\n")
  );
}
