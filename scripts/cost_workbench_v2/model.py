"""Versioned public model and projections for the workbook service."""
from dataclasses import asdict, dataclass
from decimal import Decimal
from enum import StrEnum
import re

MODEL_VERSION = "costing-model/1"
RULE_VERSION = "costing-ledger/1"
DATASET_VERSION = "costing-plugin-dataset/1"


class Scenario(StrEnum):
    ACTUAL = "actual"
    BUDGET = "budget"
    STANDARD = "standard"
    FORECAST = "forecast"


@dataclass(frozen=True)
class Period:
    """The main ledger operates on Gregorian months."""

    value: str

    def __post_init__(self):
        if (not isinstance(self.value, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", self.value)
                or self.value.startswith("0000")):
            raise ValueError("period must be YYYY-MM")

    @property
    def index(self):
        return int(self.value[:4]) * 12 + int(self.value[5:])


@dataclass(frozen=True)
class Resource:
    """Quantity-bearing input resource identified by a posting and its unit."""

    record_id: str
    quantity: str
    unit: str
    rate: str | None = None


@dataclass(frozen=True)
class CostItem:
    item_id: str
    classification: str


@dataclass(frozen=True)
class CostEvent:
    """An original posting identifier remains available in its evidence selector."""

    record_id: str
    item_id: str
    object_id: str
    period: Period
    scenario: Scenario
    currency: str
    amount: str
    resource: Resource | None = None


def cost_totals(scope):
    """Expose classified costs. The legacy direct_cost field is the posting total."""
    structure = scope["cost_type_structure"]
    return {"direct_cost": structure.get("direct", "0"),
            "indirect_cost": structure.get("indirect", "0")}


def rule_issues(result, contract):
    issues = []
    for rule in contract.get("anomalies", []):
        metric = rule["metric"]
        threshold = Decimal(rule["threshold"])
        for row in result["objects"]:
            value = row.get(metric)
            if value is None:
                continue
            current = Decimal(value)
            if (rule["op"] == "gt" and current > threshold) or (rule["op"] == "lt" and current < threshold):
                issues.append({
                    "code": rule["code"], "object_id": row["object_id"], "metric": metric,
                    "value": value, "threshold": str(threshold), "operator": rule["op"],
                    "message": rule["message"], "source_refs": row["source_refs"],
                })
    return issues



def input_records(request, result):
    """Catalog typed events for the selected objects using accepted ledger rows."""
    period = Period(request.period)
    scenario = Scenario(request.scenario)
    selected = {row["object_id"] for row in result["objects"]}
    events = []
    items = set()
    for row in request.entries:
        if row.object_id not in selected:
            continue
        resource = (Resource(row.entry_id, format(row.quantity, "f"), row.unit,
                             format(row.unit_rate, "f") if row.unit_rate is not None else None)
                    if row.quantity is not None and row.unit else None)
        event = CostEvent(row.entry_id, row.element_id, row.object_id, period,
                          scenario, row.currency, format(row.amount, "f"), resource)
        items.add((row.element_id, row.cost_type))
        events.append(asdict(event))
    for row in result["objects"]:
        items.update((part["element_id"], part["cost_type"]) for part in row["cost_components"])
    return {
        "period": asdict(period),
        "scenario": scenario.value,
        "cost_events": events,
        "cost_items": [asdict(CostItem(item, kind)) for item, kind in sorted(items)],
    }
