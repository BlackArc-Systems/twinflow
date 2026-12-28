import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { ApiError } from "./clients/transport";
import {
  assessRush,
  rushOutcome,
  verifiedPlans,
  type RushOrder,
  type RushRecord,
  type RushSource,
} from "./clients/rush";
import { MaterialCheck } from "./MaterialCheck";
import "./rush.css";

function plantTime(stamp: string | number, zone: string) {
  const date = new Date(stamp);
  if (!Number.isFinite(date.getTime())) return "Unavailable";
  return date.toLocaleString("en-GB", {
    timeZone: zone,
    dateStyle: "medium",
    timeStyle: "long",
  });
}

export function RushAssessment({
  source,
  checking,
}: {
  source: RushSource;
  checking: boolean;
}) {
  const plans = verifiedPlans(source);
  const [plan, setPlan] = useState(plans.length === 1 ? plans[0].plan_id : "");
  const [due, setDue] = useState("");
  const [key, setKey] = useState(() => crypto.randomUUID());
  const action = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const assessment = useMutation({
    mutationFn: (rush: RushOrder) => assessRush(source, plan, rush, key),
  });
  useEffect(() => {
    if (assessment.data && action.current === document.activeElement)
      heading.current?.focus();
  }, [assessment.data]);
  if (
    !plans.length ||
    !source.problem_id ||
    !source.plant_timezone ||
    !Number.isFinite(Date.parse(source.as_of))
  ) {
    return (
      <p>
        Rush assessment unavailable. Open a portfolio with a verified plan and a
        dated source.
      </p>
    );
  }
  const dueUtc = due ? Date.parse(due + "Z") : NaN;
  const validDue = dueUtc > Date.parse(source.as_of);
  const selected = plans.find((p) => p.plan_id === plan);
  const failure = assessment.error;
  return (
    <details className="ws-rush">
      <summary>Assess a rush order</summary>
      <p>
        Test one new order against a verified plan. This stores a provisional
        schedule in TwinFlow. Only the ERP can confirm customer commitments.
      </p>
      <form
        aria-label="Rush order"
        onChange={() => {
          assessment.reset();
          setKey(crypto.randomUUID());
        }}
        onSubmit={(event) => {
          event.preventDefault();
          if (
            checking ||
            !validDue ||
            !selected ||
            assessment.isPending ||
            assessment.data
          )
            return;
          const values = new FormData(event.currentTarget);
          const value = (key: string) => String(values.get(key) ?? "").trim();
          assessment.mutate({
            order_id: value("order"),
            item_id: value("item"),
            quantity: Number(value("quantity")),
            due: new Date(dueUtc).toISOString(),
            ...(value("bom") && { bom_id: value("bom") }),
            ...(value("site") && { material_site_id: value("site") }),
            ...(value("customer") && { customer_id: value("customer") }),
            ...(value("routing") && { routing_id: value("routing") }),
          });
        }}
      >
        <label className="ws-field">
          Verified source plan
          <select
            value={plan}
            onChange={(e) => setPlan(e.target.value)}
            required
          >
            <option value="">Choose a verified plan</option>
            {plans.map((p) => (
              <option value={p.plan_id} key={p.plan_id}>
                {p.candidate_id} · {p.plan_id}
              </option>
            ))}
          </select>
        </label>
        <label className="ws-field">
          New order ID
          <input name="order" maxLength={200} pattern=".*\S.*" required />
        </label>
        <label className="ws-field">
          Item ID
          <input name="item" maxLength={200} pattern=".*\S.*" required />
        </label>
        <label className="ws-field">
          Quantity
          <input
            name="quantity"
            type="number"
            step="any"
            min="0"
            onInput={(event) => {
              const input = event.currentTarget;
              input.setCustomValidity(
                input.value && !(input.valueAsNumber > 0)
                  ? "Enter a positive quantity."
                  : "",
              );
            }}
            required
          />
        </label>
        <label className="ws-field">
          Requested date and time (UTC)
          <input
            type="datetime-local"
            value={due}
            onChange={(e) => setDue(e.target.value)}
            aria-invalid={!!due && !validDue}
            aria-describedby="rush-local"
            required
          />
        </label>
        <label className="ws-field">
          Routing ID (optional)
          <input
            name="routing"
            maxLength={200}
            placeholder="Standard routing"
          />
        </label>
        <label className="ws-field">
          Customer ID (optional)
          <input name="customer" maxLength={200} />
        </label>
        <fieldset>
          <legend>Check materials (optional)</legend>
          <p>
            Enter both IDs to compare direct component needs with the stored
            inventory snapshot.
          </p>
          <label className="ws-field">
            Bill of materials ID
            <input name="bom" maxLength={200} />
          </label>
          <label className="ws-field">
            Material site ID
            <input name="site" maxLength={200} />
          </label>
        </fieldset>
        <p id="rush-local">
          {due && !validDue
            ? "Choose a date after the snapshot."
            : validDue
              ? "Requested at the plant · " +
                plantTime(dueUtc, source.plant_timezone)
              : "Enter the requested time in UTC."}{" "}
          Snapshot · {plantTime(source.as_of, source.plant_timezone)} ·{" "}
          {source.plant_timezone}
        </p>
        <button
          ref={action}
          className="ws-button"
          aria-disabled={assessment.isPending || assessment.isSuccess}
          disabled={!selected || checking || !validDue}
        >
          {assessment.isPending ? "Assessing…" : "Assess order"}
        </button>
      </form>
      {failure && (
        <div role="alert">
          {failure.message}
          {failure instanceof ApiError &&
            failure.issues.map((issue, i) =>
              issue &&
              typeof issue === "object" &&
              "message" in issue &&
              typeof issue.message === "string" ? (
                <p key={i}>{issue.message}</p>
              ) : null,
            )}
        </div>
      )}
      {assessment.data && !checking && selected && (
        <RushResult
          source={source}
          result={assessment.data}
          heading={heading}
        />
      )}
      <p>
        Delivery probability has not been evaluated. This test does not reserve
        stock or count future receipts.
      </p>
    </details>
  );
}

function RushResult({
  source,
  result,
  heading,
}: {
  heading: React.RefObject<HTMLHeadingElement>;
  source: RushSource;
  result: RushRecord;
}) {
  const format = (date: string | null) =>
    date ? plantTime(date, source.plant_timezone) : "Unavailable";
  const fromOffset = (seconds: number) =>
    plantTime(Date.parse(source.as_of) + seconds * 1000, source.plant_timezone);
  const verified =
    result.verified === true && ["OPTIMAL", "FEASIBLE"].includes(result.status);
  const estimate = verified ? result.date_estimate : null;
  const displaced = verified ? result.displaced_commitments : null;
  return (
    <section className="ws-rush-result" aria-label="Rush assessment">
      <h3 ref={heading} tabIndex={-1}>
        <span role="status">
          {result.material_evidence?.status === "short" &&
            "Material shortage. "}
          {rushOutcome(result)}
        </span>
      </h3>
      <p>
        Provisional · {result.status} ·{" "}
        {verified ? "Verified schedule" : "Unverified schedule"} · Plan{" "}
        {result.plan_id}
      </p>
      {estimate && (
        <>
          <p>
            {estimate.order_id} · {estimate.quantity} × {estimate.item_id} ·{" "}
            {source.plant_timezone}
          </p>
          <dl className="ws-contract-facts">
            <dt>Requested</dt>
            <dd>{format(estimate.requested_due_at)}</dd>
            <dt>Planned shop finish</dt>
            <dd>{format(estimate.planned_shop_finish_at)}</dd>
            <dt>Planned route finish</dt>
            <dd>{format(estimate.planned_route_finish_at)}</dd>
          </dl>
        </>
      )}
      {!!result.issues?.length && (
        <ul>
          {result.issues.map((issue, i) => (
            <li key={i}>
              {issue.code} · {issue.message}
            </li>
          ))}
        </ul>
      )}
      <MaterialCheck evidence={result.material_evidence} />
      <h4>Displaced commitments</h4>
      {!displaced ? (
        <p>Displacement evidence unavailable.</p>
      ) : !displaced.length ? (
        <p>No additional shop lateness reported.</p>
      ) : (
        <div
          className="ws-issues-table"
          role="region"
          aria-label="Delayed orders"
          tabIndex={0}
        >
          <table aria-label="Displaced commitments">
            <thead>
              <tr>
                <th>Order</th>
                <th>Shop due</th>
                <th>Original finish</th>
                <th>New finish</th>
                <th>Added lateness</th>
              </tr>
            </thead>
            <tbody>
              {displaced.map((row) => (
                <tr key={row.job_id}>
                  <th scope="row">{row.job_id}</th>
                  <td>{format(row.shop_due_at)}</td>
                  <td>{format(row.before_shop_finish_at)}</td>
                  <td>{format(row.after_shop_finish_at)}</td>
                  <td>{row.added_lateness_seconds.toLocaleString()} s</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {verified && result.relaxations.length > 0 && (
        <>
          <h4>Relaxed shop due dates</h4>
          <ul>
            {result.relaxations.map((row, i) => (
              <li key={i}>
                {row.job_id} · {fromOffset(row.old_due)} →{" "}
                {fromOffset(row.new_due)} · {row.reason}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
