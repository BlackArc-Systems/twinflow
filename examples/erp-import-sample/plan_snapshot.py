"""Build a reviewable planning result from a mapped ERP snapshot via the public SDK."""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from twinflow.sdk import TwinflowClient, TwinflowError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="A mapped twinflow.erp/1 JSON file")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--request-key", required=True, help="Reuse for an identical retry")
    args = parser.parse_args()
    client = TwinflowClient(args.url, token=os.environ.get("TWINFLOW_CALLER_TOKEN"))

    try:
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        validation = client.validate_snapshot(snapshot)
        result = {"validation": validation}
        if validation["hard_count"] or validation["snapshot_digest"] is None:
            print(json.dumps(result, indent=2))
            return 1

        built = client.build_problem_from_erp(snapshot)
        result["build"] = built
        if built["status"] != "ready" or built["problem_id"] is None:
            print(json.dumps(result, indent=2))
            return 1

        portfolio = client.solve_portfolio(
            built["problem_id"], request_key=args.request_key, time_budget_seconds=5
        )
        result["portfolio"] = portfolio
        plan_id = portfolio["recommended_plan_id"]
        if plan_id is None or not any(
            candidate["plan_id"] == plan_id and candidate["verified"]
            for candidate in portfolio["statuses"]
        ):
            print(json.dumps(result, indent=2))
            return 1

        result["menu"] = client.get_pareto_menu(portfolio["portfolio_id"])
        result["plan_id"] = plan_id
        offset = 0
        last_operation_end = {}
        while offset is not None:
            page = client.get_plan(plan_id, offset=offset)
            for assignment in page["assignments"]:
                order = assignment["job_id"]
                if order is not None:
                    last_operation_end[order] = max(
                        last_operation_end.get(order, 0.0), assignment["end"]
                    )
            offset = page["next_offset"]

        origin = datetime.fromisoformat(snapshot["as_of"]).astimezone(UTC)
        plant_timezone = ZoneInfo(snapshot["plant_timezone"])
        result["last_scheduled_operation_end_by_job"] = {
            order: (origin + timedelta(seconds=end)).astimezone(plant_timezone).isoformat()
            for order, end in sorted(last_operation_end.items())
        }
        print(json.dumps(result, indent=2))
        return 0
    except (TwinflowError, OSError, ValueError, ZoneInfoNotFoundError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
