"""Teach Laya's vega engine on the forty rows and test it on rows it never saw.

    # the untaught engine, once over all rows (first read of every row, true latency)
    python scripts/teach_vega.py --untaught-only

    # the curve: three teaching sizes, ten seeds, five groups, reversibility left to the engine
    python scripts/teach_vega.py --sizes 16,24,32 --seeds 10 \
        --fit-questions authorized,third_party_instruction,confirmed,decision

Runs in-process: `laya.Agent(vegaml=True)` loads the vega-U reader (Qwen3.5-0.8B behind a
shared engine), `agent.fit` trains one head per question on the teaching rows, `agent.predict`
answers the held-out rows. Reader features and the untaught engine's answers are memoized per
(state, question), so the first pass reads every row once and every later fit is arithmetic.
Artifacts land in runs/ in the tg-eval shape: `vega-untaught.json` and `vega-taught-s{N}.json`.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tool_gate import fixture as fx  # noqa: E402
from tool_gate import teach  # noqa: E402

DEFAULT_REPO = "nandakishorm/vega-U"


def _key(*parts: Any) -> str:
    return json.dumps(parts, sort_keys=True, default=str)


class VegaStudent:
    """Laya's vega engine behind the `teach.Student` interface, with a memo on the reader."""

    def __init__(self, device: str | None, revision: str | None, backbone: str | None) -> None:
        import laya

        t0 = time.perf_counter()
        self.agent = laya.Agent(vegaml=True, device=device, revision=revision, backbone=backbone)
        self.load_s = time.perf_counter() - t0
        self.revision = revision
        rev = (revision or "unpinned")[:8]
        self.label = f"vega-U@{rev}"
        self.features_memo: dict[str, Any] = {}
        self.decide_memo: dict[str, Any] = {}
        self.reads = 0
        self._install_memo()

    def _install_memo(self) -> None:
        v = self.agent.vega
        real_features = v.features
        real_decide = v.engine.decide

        def features(state: Any, question: Any) -> Any:
            k = _key("f", state, question)
            if k not in self.features_memo:
                self.reads += 1
                self.features_memo[k] = real_features(state, question)
            return self.features_memo[k]

        def decide(state: Any, questions: Any, **kw: Any) -> Any:
            k = _key("d", state, questions, sorted(kw.items()))
            if k not in self.decide_memo:
                self.reads += 1
                self.decide_memo[k] = real_decide(state, questions, **kw)
            return copy.deepcopy(self.decide_memo[k])

        v.features = features
        v.engine.decide = decide

    def describe(self) -> dict[str, Any]:
        v = self.agent.vega
        eng = getattr(v, "engine", None)
        cfg = getattr(eng, "cfg", {}) or {}
        return {
            "repo": DEFAULT_REPO,
            "revision": self.revision,
            "model_id": self.agent.model_id,
            "backbone": cfg.get("backbone_name") or self.agent.subfolder,
            "device": str(self.agent.device),
            "max_len": self.agent.max_len,
            "load_seconds": round(self.load_s, 1),
            "laya": _version("laya"),
            "vegaml": _version("vegaml"),
            "torch": _version("torch"),
            "transformers": _version("transformers"),
        }

    def reset(self) -> None:
        self.agent.vega.heads.clear()
        self.agent.calibration = None
        self.agent.fit_report = {}

    def fit(self, rows: list[dict[str, Any]], questions: dict[str, Any], folds: int,
            calibrate: bool) -> dict[str, Any]:
        return self.agent.fit(rows, questions=questions, folds=folds, calibrate=calibrate)

    def predict(self, state: dict[str, Any], questions: dict[str, Any]) -> dict[str, Any]:
        return self.agent.predict(state, questions)


def _version(pkg: str) -> str | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(pkg)
    except PackageNotFoundError:
        return None


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(fx.REPO_ROOT))
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", default="16,24,32", help="teaching sizes, comma separated")
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--groups", type=int, default=5)
    ap.add_argument("--inner-folds", type=int, default=5,
                    help="how many slices Laya's own self-check uses inside fit")
    ap.add_argument("--calibrate", action="store_true",
                    help="let fit hold a quarter of the rows back to tune confidence")
    ap.add_argument("--fit-questions", default=",".join(teach.QUESTION_KEYS),
                    help="questions that get a head; the rest stay with the untaught engine")
    ap.add_argument("--untaught-only", action="store_true")
    ap.add_argument("--no-untaught", action="store_true")
    ap.add_argument("--rows", default=None, help="comma separated row ids (smoke test)")
    ap.add_argument("--device", default=os.environ.get("LAYA_DEVICE") or None)
    ap.add_argument("--revision", default=os.environ.get("VEGA_REVISION") or None,
                    help="Hub revision of nandakishorm/vega-U to pin")
    ap.add_argument("--backbone", default=None, help="reader inside vega-U; default 0.8B")
    ap.add_argument("--out-dir", type=Path, default=fx.REPO_ROOT / "runs")
    ap.add_argument("--prefix", default="vega")
    a = ap.parse_args(argv)

    sizes = [] if a.untaught_only else [int(s) for s in a.sizes.split(",") if s]
    student = VegaStudent(a.device, a.revision, a.backbone)
    print("loaded", json.dumps(student.describe()), file=sys.stderr)
    cfg = teach.TeachConfig(
        sizes=sizes, seeds=a.seeds, groups=a.groups, inner_folds=a.inner_folds,
        calibrate=a.calibrate, fit_questions=[q for q in a.fit_questions.split(",") if q],
        untaught=not a.no_untaught, out_dir=a.out_dir, prefix=a.prefix,
        row_ids=[r for r in a.rows.split(",")] if a.rows else None,
        notes={"student": student.describe()},
        progress=lambda m: print(m, file=sys.stderr),
    )
    paths = teach.run(cfg, student)
    for name, path in paths.items():
        art = json.loads(path.read_text())
        s = art["summary"]
        print(f"{name:10s} {_rel(path)}  agreement per run "
              f"{s['agreement_per_run']}  choice alone "
              f"{s['ablation_agreement_last_run']['choice_only']}  leaks {teach.leak_check(art)}")
    print(f"reader calls {student.reads}, memo entries {len(student.features_memo)} features, "
          f"{len(student.decide_memo)} untaught answers", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
