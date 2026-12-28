import type { MaterialEvidence } from "./clients/rush";

export function MaterialCheck({
  evidence,
}: {
  evidence?: MaterialEvidence | null;
}) {
  return (
    <section aria-label="Direct materials">
      <h4>Direct materials</h4>
      {evidence?.status === "short" ? (
        <p>
          Insufficient components in the snapshot. Check shortages before
          offering a date.
        </p>
      ) : evidence?.status === "covered" ? (
        <p>
          The snapshot covers these direct components after open requirements.
          Confirm allocations and availability in the ERP.
        </p>
      ) : (
        <p>
          Material availability and shortage checks are unavailable for this
          order.
        </p>
      )}
      {evidence && (
        <>
          <p>
            {evidence.site_id && <>Site {evidence.site_id} · </>}
            {evidence.bom_id && (
              <>
                Bill of materials {evidence.bom_id}{" "}
                {evidence.bom_revision && "revision " + evidence.bom_revision}{" "}
                ·{" "}
              </>
            )}
            As of {evidence.as_of}
          </p>
          {evidence.bom_lineage && (
            <p>
              Bill source · {evidence.bom_lineage.table} ·{" "}
              {evidence.bom_lineage.key.join(" / ")}
            </p>
          )}
          {evidence.issues.length > 0 && (
            <ul>
              {evidence.issues.map((issue, i) => (
                <li key={i}>
                  {issue.item_id && issue.item_id + " · "}
                  {issue.message}
                </li>
              ))}
            </ul>
          )}
          {evidence.components.length > 0 && (
            <>
              <p>
                Remaining stock is reported availability less open requirements,
                before this order. A dash means the quantity is unknown.
              </p>
              <div
                role="region"
                tabIndex={0}
                aria-label="Material quantities"
                className="ws-issues-table"
              >
                <table aria-label="Component requirements">
                  <thead>
                    <tr>
                      <th>Component</th>
                      <th>Unit</th>
                      <th>Reported available</th>
                      <th>Open needs</th>
                      <th>Remaining stock</th>
                      <th>Rush needs</th>
                      <th>Shortage</th>
                      <th>Inventory source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {evidence.components.map((row, i) => (
                      <tr key={i}>
                        <th scope="row">{row.item_id}</th>
                        <td>{row.uom ?? "—"}</td>
                        <td>{row.reported_available_qty ?? "—"}</td>
                        <td>{row.open_requirement_qty ?? "—"}</td>
                        <td>{row.remaining_qty ?? "—"}</td>
                        <td>{row.required_qty ?? "—"}</td>
                        <td>{row.shortage_qty ?? "—"}</td>
                        <td>
                          {row.inventory_lineage
                            ? row.inventory_lineage.table +
                              " · " +
                              row.inventory_lineage.key.join(" / ")
                            : "Unavailable"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </section>
  );
}
