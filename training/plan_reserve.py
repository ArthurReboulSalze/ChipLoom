"""Read the plans of modules you own into a reserve a writer draws from.

    python training/plan_reserve.py MODULES [MODULES ...] --output exports/plans-name.jsonl

A plan says which phrase each channel plays at each order of a song (`tracker4agents/plans.py`): numbers only, no
note and no file name. `write.py --plans` draws one plan per song from the reserve, so its songs are built like
real ones and differ from one another. Each line still describes one of your songs: the file stays on your machine,
like the dataset. Prints counts. Needs the checkout only, not the training environment.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tracker4agents import plans  # noqa: E402
from tracker4agents.model import ValidationError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("sources", type=Path, nargs="+", help="MOD and XM files, folders or ZIP archives.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--min-orders", type=int, default=6)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    try:
        summary = plans.reserve(args.sources, args.output, args.min_orders, args.overwrite)
    except ValidationError as exc:
        parser.error(str(exc))
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
