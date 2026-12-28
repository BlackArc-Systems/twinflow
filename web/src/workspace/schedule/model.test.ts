import { describe, expect, it } from "vitest";
import { operationRows, readProblem, updateOperation } from "./model";

const input = {
  schema_version: "2.0",
  problem: {
    id: "test",
    jobs: [
      {
        id: "A",
        due: 12,
        operations: [
          {
            id: "cut",
            work_center_id: "mill",
            quantity: 2,
            options: [{ machine_id: "x", fixed_seconds: 2, unit_seconds: 3 }],
            pin: { earliest_start: 3 },
          },
        ],
      },
    ],
    machines: [{ id: "x", calendar_id: "regular" }],
  },
  profile: { frozen_zone: { until: 6, tolerance: 1 } },
  previous_plan: {
    assignments: [{ machine_id: "x", operation_id: "cut", start: 5 }],
  },
};

describe("version 2 schedule edits", () => {
  it("respects the prior plan boundary and frozen assignments", () => {
    const doc = readProblem(JSON.stringify(input))!;
    const [row] = operationRows(doc);
    expect(row.locked).toBe("Frozen");
    expect(() => updateOperation(doc, row, "due", "9")).toThrow("Locked");
  });
  it("keeps pin windows and other input data intact", () => {
    const doc = readProblem(JSON.stringify({ ...input, previous_plan: null }))!;
    const [row] = operationRows(doc);
    expect(() => updateOperation(doc, row, "machine", "unqualified")).toThrow(
      "qualified",
    );
    const changed = JSON.parse(updateOperation(doc, row, "machine", "x"));
    expect(changed.problem.jobs[0].operations[0].pin).toEqual({
      earliest_start: 3,
      machine_id: "x",
    });
    expect(changed.problem.machines).toEqual(input.problem.machines);
    expect(doc.problem.jobs[0].operations[0].pin).toEqual({
      earliest_start: 3,
    });
  });
});
