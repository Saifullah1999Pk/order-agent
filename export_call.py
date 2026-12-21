"""Export a saved restaurant call report for voiceregress (order_agent/evaltools/export_call.py does the work).

    uv run python export_call.py reports/<call>.json --choice bundu_khan --timezone Asia/Karachi -o call.json
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from order_agent.evaltools.export_call import export
from order_agent.jobs.registry import RESTAURANT_ORDER, JobRegistry

RESTAURANTS = Path(__file__).resolve().parent / "restaurants"


def _inputs(choice: str, fields: str | None) -> dict[str, Any]:
    """The call request; without ``fields``, what the call page fills in for this restaurant."""
    body = {"job_id": RESTAURANT_ORDER, "choice_id": choice, "fields": json.loads(fields) if fields else None}
    request = JobRegistry(RESTAURANTS).parse_request(body)
    return {"job_id": request.job_id, "choice_id": request.choice_id, "fields": request.fields}


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("report", type=Path)
    parser.add_argument("--choice", required=True, help="the restaurant's id, e.g. bundu_khan")
    parser.add_argument("--fields", help="the page's fields as JSON; default: what the page fills in")
    parser.add_argument("--timezone", required=True, help="where the call was started, e.g. Asia/Karachi")
    parser.add_argument("--agent-version", help="the commit that answered the call, if known")
    parser.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args(argv)
    call = export(json.loads(args.report.read_text(encoding="utf-8")), call_id=args.report.stem, timezone=args.timezone,
                  agent_inputs=_inputs(args.choice, args.fields), agent_version=args.agent_version)
    args.output.write_text(json.dumps(call, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
