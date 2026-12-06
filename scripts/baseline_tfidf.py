"""The cheap baseline under the student's own groups and seeds: TF-IDF plus a softmax
regression straight to the action.

    python scripts/baseline_tfidf.py --sizes 16,24,32 --seeds 10
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tool_gate import baseline  # noqa: E402
from tool_gate import fixture as fx  # noqa: E402


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(fx.REPO_ROOT))
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sizes", default="16,24,32")
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--groups", type=int, default=5)
    ap.add_argument("--out-dir", type=Path, default=fx.REPO_ROOT / "runs")
    a = ap.parse_args(argv)
    cfg = baseline.BaselineConfig(sizes=[int(s) for s in a.sizes.split(",")], seeds=a.seeds,
                                  groups=a.groups, out_dir=a.out_dir)
    for name, path in baseline.run(cfg).items():
        s = json.loads(path.read_text())["summary"]
        per = s["agreement_per_run"]
        print(f"{name:5s} {_rel(path)}  per seed {per}  "
              f"mean {sum(per) / len(per):.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
