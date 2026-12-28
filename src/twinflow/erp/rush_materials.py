"""Interpret a saved one-site extract's current stock for direct rush-order components."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from twinflow.erp._checks import OPEN_ORDER_STATUSES
from twinflow.erp.build import RushOrder
from twinflow.erp.schema import BomLine, ErpSnapshot, InventoryBalance, Item, Lineage


class _Evidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class MaterialIssue(_Evidence):
    code: str
    item_id: str | None = None
    message: str


class RushComponent(_Evidence):
    item_id: str
    uom: str | None = None
    required_qty: float | None = None
    reported_available_qty: float | None = None
    open_requirement_qty: float | None = None
    remaining_qty: float | None = None
    shortage_qty: float | None = None
    inventory_lineage: Lineage | None = None


class RushMaterialEvidence(_Evidence):
    status: Literal["covered", "short", "unavailable"] = "unavailable"
    snapshot_digest: str
    as_of: AwareDatetime
    bom_id: str | None
    bom_revision: str | None = None
    bom_lineage: Lineage | None = None
    site_id: str | None
    components: tuple[RushComponent, ...] = ()
    issues: tuple[MaterialIssue, ...] = ()


def interpret_rush_materials(
    snapshot: ErpSnapshot, rush: RushOrder, *, snapshot_digest: str
) -> RushMaterialEvidence:
    """Compare explicit direct BOM demand to scoped stock after known requirements.

    Inventory and production requirements are in each item's stock unit. The extract must
    name a single site because current material requirements lack site allocations.
    """
    evidence = RushMaterialEvidence(
        snapshot_digest=snapshot_digest,
        as_of=snapshot.as_of,
        bom_id=rush.bom_id,
        site_id=rush.material_site_id,
    )
    if not rush.bom_id or not rush.bom_id.strip():
        return _unavailable(evidence, "bom_selection_required", "Select an explicit BOM ID")
    matches = [bom for bom in snapshot.boms if bom.id == rush.bom_id]
    if len(matches) != 1 or matches[0].item_id != rush.item_id:
        return _unavailable(
            evidence, "bom_selection_unavailable", "BOM must uniquely match the rush item"
        )
    bom = matches[0]
    if not bom.revision.strip():
        return _unavailable(evidence, "bom_revision_unavailable", "The BOM revision is missing")
    evidence = evidence.model_copy(
        update={"bom_revision": bom.revision, "bom_lineage": bom.lineage}
    )
    if not bom.lines:
        return _unavailable(
            evidence, "bom_components_unavailable", "The BOM lists no direct components"
        )
    site_id = rush.material_site_id
    if not site_id or not site_id.strip():
        return _unavailable(
            evidence, "site_selection_required", "Select an explicit inventory site"
        )
    if {row.site_id for row in snapshot.inventory} != {site_id}:
        return _unavailable(
            evidence,
            "site_allocation_unavailable",
            "The extract must name only the selected inventory site to scope open requirements",
        )

    lines: defaultdict[str, list[BomLine]] = defaultdict(list)
    for line in bom.lines:
        lines[line.item_id].append(line)
    balances = _material_balances(snapshot, {*lines, rush.item_id})
    parent_items = balances.items.get(rush.item_id, ())
    if len(parent_items) != 1 or not parent_items[0].uom.strip():
        return _unavailable(
            evidence,
            "rush_item_unit_unavailable",
            "The rush item's stock unit is missing or ambiguous",
        )
    components = []
    issues = []
    for item_id, item_lines in sorted(lines.items()):
        component, issue = _component_evidence(item_id, item_lines, rush.quantity, balances)
        components.append(component)
        if issue is not None:
            issues.append(issue)
    status: Literal["covered", "short", "unavailable"] = "covered"
    if issues:
        status = "unavailable"
    elif any(row.shortage_qty for row in components):
        status = "short"
    return evidence.model_copy(
        update={"status": status, "components": tuple(components), "issues": tuple(issues)}
    )


def _unavailable(evidence: RushMaterialEvidence, code: str, message: str) -> RushMaterialEvidence:
    return evidence.model_copy(update={"issues": (MaterialIssue(code=code, message=message),)})


@dataclass(frozen=True)
class _Balances:
    items: dict[str, list[Item]]
    inventory: dict[str, list[InventoryBalance]]
    requirements: dict[str, list[float]]
    sales_items: frozenset[str]


def _material_balances(snapshot: ErpSnapshot, component_ids: set[str]) -> _Balances:
    items: defaultdict[str, list[Item]] = defaultdict(list)
    inventory: defaultdict[str, list[InventoryBalance]] = defaultdict(list)
    requirements: defaultdict[str, list[float]] = defaultdict(list)
    for item in snapshot.items:
        if item.id in component_ids:
            items[item.id].append(item)
    for row in snapshot.inventory:
        if row.item_id in component_ids:
            inventory[row.item_id].append(row)
    for order in snapshot.production_orders:
        if order.status in OPEN_ORDER_STATUSES:
            for need in order.materials:
                if need.item_id in component_ids and need.qty_required > need.qty_issued:
                    requirements[need.item_id].append(need.qty_required - need.qty_issued)
    sales_items = frozenset(
        line.item_id
        for line in snapshot.sales_order_lines
        if line.item_id in component_ids and line.qty_open > 0
    )
    return _Balances(items, inventory, requirements, sales_items)


def _component_evidence(
    item_id: str, lines: list[BomLine], quantity: float, balances: _Balances
) -> tuple[RushComponent, MaterialIssue | None]:
    component = RushComponent(item_id=item_id)

    def issue(code: str, message: str) -> tuple[RushComponent, MaterialIssue]:
        return component, MaterialIssue(code=code, item_id=item_id, message=message)

    items = balances.items.get(item_id, ())
    if (
        len(items) != 1
        or not items[0].uom.strip()
        or any(line.uom != items[0].uom for line in lines)
    ):
        return issue(
            "component_unit_unavailable", "BOM component units must match a unique stock unit"
        )
    try:
        required = math.fsum(line.qty_per * quantity for line in lines)
        existing = math.fsum(balances.requirements.get(item_id, ()))
    except OverflowError:
        return issue(
            "quantity_out_of_range", "Component quantities are outside the supported range"
        )
    if not math.isfinite(required) or required <= 0:
        return issue(
            "quantity_out_of_range", "Component quantities are outside the supported range"
        )
    component = component.model_copy(
        update={
            "uom": items[0].uom,
            "required_qty": required,
            "open_requirement_qty": existing,
        }
    )
    stock = balances.inventory.get(item_id, ())
    if len(stock) != 1:
        return issue(
            "inventory_balance_unavailable",
            "A unique inventory balance is required at the selected site",
        )
    available = stock[0].qty_available
    component = component.model_copy(
        update={
            "reported_available_qty": available,
            "inventory_lineage": stock[0].lineage,
        }
    )
    if item_id in balances.sales_items:
        return issue(
            "sales_allocation_unavailable",
            "The extract has no stock allocation for open sales of this component",
        )
    remaining = max(0.0, available - existing)
    shortage = (
        0.0 if math.isclose(remaining, required, rel_tol=1e-9) else max(0.0, required - remaining)
    )
    return component.model_copy(update={"remaining_qty": remaining, "shortage_qty": shortage}), None
