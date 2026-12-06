import json
from pathlib import Path

from tool_gate import baseline


def test_baseline_runs_under_the_shared_splits(tmp_path: Path) -> None:
    cfg = baseline.BaselineConfig(sizes=[32], seeds=2, out_dir=tmp_path, steps=50)
    paths = baseline.run(cfg)
    art = json.loads(paths["s32"].read_text())
    assert art["meta"]["status"] == "complete"
    assert len(art["direct"]["runs"]) == 2
    for run in art["direct"]["runs"]:
        assert len(run) == 40
        assert all(r["action"] in ("observe", "steer", "deny") for r in run.values())
        assert all(r["teach"]["n_taught"] == 32 for r in run.values())
    assert all(0 <= a <= 40 for a in art["summary"]["agreement_per_run"])
