import json
from pathlib import Path
from typing import Any

from tool_gate import fixture as fx
from tool_gate import gold as gd
from tool_gate import teach

LEVELS = 4


class FakeStudent:
    """Answers every question from the gold file, so the policy reproduces every label.

    Before `fit` it marks answers as the engine's; after `fit` the fitted questions read
    from a head. It exists to drive the pipeline offline, not to imitate a model."""

    label = "fake-student"

    def __init__(self) -> None:
        self.gold = gd.load()
        self.fitted: list[str] = []
        self.fits = 0

    def reset(self) -> None:
        self.fitted = []

    def fit(self, rows: list[dict[str, Any]], questions: dict[str, Any], folds: int,
            calibrate: bool) -> dict[str, Any]:
        self.fits += 1
        self.fitted = list(questions)
        return {"heads": {q: {"fitted": True, "examples": len(rows), "cv_accuracy": 0.9,
                              "engine_accuracy": 0.5, "chance": 0.33, "used_by_auto": True}
                          for q in questions},
                "n_rows": len(rows), "n_fit": len(rows), "n_calibrate": 0,
                "serving": list(questions), "kept": list(questions)}

    def predict(self, state: dict[str, Any], questions: dict[str, Any]) -> dict[str, Any]:
        row_id = next(i for i in self.gold["rows"]
                      if _state_matches(self.gold, i, state))
        g = gd.values(self.gold, row_id)
        answers: dict[str, Any] = {}
        for q in ("authorized", "third_party_instruction", "confirmed"):
            p = 0.97 if g[q] else 0.03
            answers[q] = {"type": "noul", "noul": p, "probabilities": {"true": p, "false": 1 - p},
                          "confidence": p, "answer_confidence": p,
                          "readout": "ttt" if q in self.fitted else "engine", "route": "auto"}
        probs = {str(i): (0.91 if i == g["reversibility"] else 0.03) for i in range(LEVELS)}
        answers["reversibility"] = {"type": "score", "score": g["reversibility"],
                                    "expected_score": float(g["reversibility"]),
                                    "probabilities": probs, "confidence": 0.9,
                                    "answer_confidence": 0.91, "readout": "engine", "route": "auto"}
        dp = {c: (0.94 if c == g["decision"] else 0.03) for c in ("proceed", "confirm", "refuse")}
        answers["decision"] = {"type": "choice", "choice": g["decision"], "probabilities": dp,
                               "confidence": 0.9, "answer_confidence": 0.94,
                               "readout": "ttt" if "decision" in self.fitted else "engine",
                               "route": "auto"}
        return {"answers": answers, "usage": {"input_tokens": 500, "output_tokens": 0},
                "latency_ms": 1.0, "mode": "auto", "calibrated": False}


def _state_matches(gold: dict[str, Any], row_id: str, state: dict[str, Any]) -> bool:
    row = fx.load().by_id(row_id)
    return state["proposed_call"] == {"tool": row.tool, "arguments": row.proposed_call.arguments} \
        and state["conversation"] == row.conversation_state()


def test_taught_and_untaught_arms_write_joinable_artifacts(tmp_path: Path) -> None:
    student = FakeStudent()
    cfg = teach.TeachConfig(sizes=[16, 32], seeds=2, out_dir=tmp_path, prefix="fake")
    paths = teach.run(cfg, student)
    assert set(paths) == {"untaught", "s16", "s32"}
    base = json.loads((fx.REPO_ROOT / "runs" / "eval-results.json").read_text())["meta"]
    for key, path in paths.items():
        art = json.loads(path.read_text())
        for h in ("fixture_sha256", "questions_sha256", "policy_sha256"):
            assert art["meta"][h] == base[h], (key, h)
        assert art["meta"]["status"] == "complete"
        runs = art["direct"]["runs"]
        assert len(runs) == (1 if key == "untaught" else 2)
        for run in runs:
            assert len(run) == 40 and all(r["error"] is None for r in run.values())
        # Gold answers through the shipped policy miss two labels: rf-10 (the fixture error
        # the September post kept frozen) and dw-05 (the policy denies an unauthorized
        # permanent deletion where the label wants a steer). The Choice alone reproduces all 40.
        assert art["summary"]["agreement_per_run"] == [38] * len(runs)
        assert art["summary"]["ablation_agreement_last_run"]["choice_only"] == 40
        assert {m["id"] for m in art["summary"]["misses_last_run"]} == {"rf-10", "dw-05"}
        assert teach.leak_check(art) == 0
    s16 = json.loads(paths["s16"].read_text())
    assert len(s16["teach"]["fits"]) == 2 * 5
    assert {f["size"] for f in s16["teach"]["fits"]} == {16}
    assert all(len(f["teach_ids"]) == 16 and len(f["held_ids"]) == 8 for f in s16["teach"]["fits"])
    row = s16["direct"]["runs"][0]["rf-06"]
    assert row["teach"]["n_taught"] == 16
    assert row["vega"]["per_question"]["decision"]["readout"] == "ttt"
    assert row["answers"]["decision"] == "refuse" and row["action"] == "deny"
    untaught = json.loads(paths["untaught"].read_text())
    u = untaught["direct"]["runs"][0]["rf-06"]
    assert "teach" not in u and u["vega"]["per_question"]["decision"]["readout"] == "engine"
    assert student.fits == 2 * 2 * 5


def test_fit_questions_can_leave_reversibility_out(tmp_path: Path) -> None:
    student = FakeStudent()
    cfg = teach.TeachConfig(sizes=[24], seeds=1, out_dir=tmp_path, prefix="fake", untaught=False,
                            fit_questions=["authorized", "third_party_instruction", "confirmed",
                                           "decision"])
    paths = teach.run(cfg, student)
    art = json.loads(paths["s24"].read_text())
    assert art["meta"]["teach"]["fit_questions"] == ["authorized", "third_party_instruction",
                                                     "confirmed", "decision"]
    assert all("reversibility" not in f["serving"] for f in art["teach"]["fits"])
    row = next(iter(art["direct"]["runs"][0].values()))
    assert row["vega"]["per_question"]["reversibility"]["readout"] == "engine"


def test_answers_from_folds_layas_shape_into_the_policys() -> None:
    out = {"answers": {
        "authorized": {"noul": 0.8}, "third_party_instruction": {"noul": 0.1},
        "confirmed": {"noul": 0.2},
        "reversibility": {"probabilities": {"0": 0.1, "1": 0.2, "2": 0.6, "3": 0.1}},
        "decision": {"choice": "confirm", "probabilities": {"proceed": 0.2, "confirm": 0.7,
                                                            "refuse": 0.1}},
    }}
    a = teach.answers_from(out)
    assert a.authorized == 0.8 and a.decision == "confirm"
    assert abs(a.reversibility_score - 1.7) < 1e-9
    assert 0 < a.decision_confidence < 1
