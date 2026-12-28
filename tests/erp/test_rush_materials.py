"""Rush material evidence uses explicit canonical BOM and current scoped stock."""

from datetime import timedelta
from pathlib import Path

import pytest

from twinflow.erp.build import RushOrder
from twinflow.erp.digest import snapshot_digest
from twinflow.erp.rush_materials import RushMaterialEvidence, interpret_rush_materials
from twinflow.erp.schema import ErpSnapshot

_SAMPLE = Path(__file__).resolve().parents[2] / "examples/erp-import-sample/erp-snapshot.json"
_WIRE = "WIRE-MW-0.8"


@pytest.fixture(scope="module")
def ridgeview() -> ErpSnapshot:
    return ErpSnapshot.model_validate_json(_SAMPLE.read_text())


@pytest.fixture
def rush(ridgeview: ErpSnapshot) -> RushOrder:
    return RushOrder(
        order_id="RUSH-1",
        item_id="SPR-001",
        quantity=1.0,
        due=ridgeview.as_of + timedelta(days=10),
        bom_id="BOM-SPR-001",
        material_site_id="MAIN",
    )


def _evidence(snapshot: ErpSnapshot, rush: RushOrder) -> RushMaterialEvidence:
    return interpret_rush_materials(snapshot, rush, snapshot_digest=snapshot_digest(snapshot))


def test_rush_material_netting_counts_no_purchase_lines(
    ridgeview: ErpSnapshot, rush: RushOrder
) -> None:
    evidence = _evidence(ridgeview, rush)

    assert evidence.status == "short"
    assert evidence.as_of == ridgeview.as_of
    assert evidence.snapshot_digest == snapshot_digest(ridgeview)
    assert evidence.site_id == "MAIN"
    assert evidence.bom_id == "BOM-SPR-001" and evidence.bom_revision == "A"
    rows = {row.item_id: row for row in evidence.components}
    wire = rows[_WIRE]
    assert wire.uom == "lb" and wire.inventory_lineage is not None
    assert wire.reported_available_qty == pytest.approx(68.628)
    assert wire.open_requirement_qty == pytest.approx(106.815)
    assert wire.remaining_qty == 0.0
    assert wire.required_qty == wire.shortage_qty == pytest.approx(0.0541)
    assert rows["BOX-STD"].shortage_qty == 0.0

    no_purchases = ridgeview.model_copy(update={"purchase_lines": ()})
    assert _evidence(no_purchases, rush).components == evidence.components


@pytest.mark.parametrize(
    ("update", "code"),
    [
        ({"bom_id": None}, "bom_selection_required"),
        ({"bom_id": "BOM-SPR-002"}, "bom_selection_unavailable"),
        ({"material_site_id": None}, "site_selection_required"),
        ({"material_site_id": "OTHER"}, "site_allocation_unavailable"),
    ],
)
def test_material_scope_requires_explicit_matching_bom_and_site(
    ridgeview: ErpSnapshot,
    rush: RushOrder,
    update: dict[str, str | None],
    code: str,
) -> None:
    evidence = _evidence(ridgeview, rush.model_copy(update=update))
    assert evidence.status == "unavailable"
    assert evidence.components == ()
    assert [issue.code for issue in evidence.issues] == [code]


@pytest.mark.parametrize("other_site", [None, "OTHER"])
def test_material_scope_does_not_allocate_unscoped_or_mixed_sites(
    ridgeview: ErpSnapshot,
    rush: RushOrder,
    other_site: str | None,
) -> None:
    another = ridgeview.inventory[0].model_copy(update={"site_id": other_site})
    scoped = ridgeview.model_copy(update={"inventory": (*ridgeview.inventory, another)})
    evidence = _evidence(scoped, rush)
    assert evidence.status == "unavailable" and not evidence.components
    assert evidence.issues[0].code == "site_allocation_unavailable"


def test_material_evidence_does_not_infer_the_bom_or_rush_item_unit(
    ridgeview: ErpSnapshot, rush: RushOrder
) -> None:
    bom = next(bom for bom in ridgeview.boms if bom.id == rush.bom_id)
    ambiguous = ridgeview.model_copy(
        update={"boms": (bom, bom.model_copy(update={"revision": "B"}))}
    )
    evidence = _evidence(ambiguous, rush)
    assert evidence.status == "unavailable" and evidence.bom_revision is None
    assert evidence.issues[0].code == "bom_selection_unavailable"

    missing_unit = ridgeview.model_copy(
        update={
            "items": tuple(
                item.model_copy(update={"uom": " "}) if item.id == rush.item_id else item
                for item in ridgeview.items
            )
        }
    )
    evidence = _evidence(missing_unit, rush)
    assert evidence.status == "unavailable" and not evidence.components
    assert evidence.issues[0].code == "rush_item_unit_unavailable"


def test_held_requirement_is_reserved_and_closed_requirement_is_excluded(
    ridgeview: ErpSnapshot,
    rush: RushOrder,
) -> None:
    order = next(
        order
        for order in ridgeview.production_orders
        if any(need.item_id == _WIRE for need in order.materials)
    )
    need = next(need for need in order.materials if need.item_id == _WIRE)
    waiting = order.model_copy(
        update={
            "status": "on_hold",
            "materials": (need.model_copy(update={"qty_required": 4, "qty_issued": 1}),),
        }
    )
    closed = order.model_copy(update={"id": "CLOSED", "status": "closed", "materials": (need,)})
    stock = tuple(
        row.model_copy(update={"qty_available": 10}) if row.item_id == _WIRE else row
        for row in ridgeview.inventory
    )
    snapshot = ridgeview.model_copy(
        update={"production_orders": (waiting, closed), "inventory": stock}
    )
    evidence = _evidence(snapshot, rush.model_copy(update={"quantity": 100}))
    wire = next(row for row in evidence.components if row.item_id == _WIRE)
    assert evidence.status == "covered"
    assert wire.open_requirement_qty == 3.0
    assert wire.remaining_qty == 7.0
    assert wire.required_qty == pytest.approx(5.41)
    assert wire.shortage_qty == 0.0


def test_material_unit_and_inventory_gaps_are_unavailable(
    ridgeview: ErpSnapshot, rush: RushOrder
) -> None:
    bom = next(bom for bom in ridgeview.boms if bom.id == rush.bom_id)
    conflicting = bom.model_copy(
        update={
            "lines": tuple(
                line.model_copy(update={"uom": "kg"}) if line.item_id == _WIRE else line
                for line in bom.lines
            )
        }
    )
    snapshot = ridgeview.model_copy(
        update={
            "boms": (conflicting,),
            "inventory": tuple(row for row in ridgeview.inventory if row.item_id != "BOX-STD"),
        }
    )
    evidence = _evidence(snapshot, rush)
    assert evidence.status == "unavailable"
    assert {issue.item_id: issue.code for issue in evidence.issues} == {
        _WIRE: "component_unit_unavailable",
        "BOX-STD": "inventory_balance_unavailable",
    }
    assert all(row.shortage_qty is None for row in evidence.components)


def test_material_sales_demand_with_no_allocation_is_unavailable(
    ridgeview: ErpSnapshot, rush: RushOrder
) -> None:
    sale = ridgeview.sales_order_lines[0].model_copy(update={"item_id": _WIRE, "qty_open": 8.0})
    snapshot = ridgeview.model_copy(update={"sales_order_lines": (sale,)})
    evidence = _evidence(snapshot, rush)
    wire = next(row for row in evidence.components if row.item_id == _WIRE)
    assert evidence.status == "unavailable"
    assert evidence.issues[0].code == "sales_allocation_unavailable"
    assert wire.reported_available_qty == pytest.approx(68.628)
    assert wire.remaining_qty is None and wire.shortage_qty is None
