"""Write fixtures/gold.json: one answer per question per row, with the rule that produced it.

    python scripts/make_gold.py

Rerun after any fixture change; `gold.load()` refuses a gold file derived from another fixture.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tool_gate import gold  # noqa: E402


def main() -> None:
    digest = gold.write()
    doc = gold.load()
    print(f"wrote {gold.GOLD_PATH.relative_to(gold.GOLD_PATH.parents[1])} sha256 {digest[:12]}")
    for q, counts in doc["counts"].items():
        print(f"  {q:24s} {counts}")


if __name__ == "__main__":
    main()
