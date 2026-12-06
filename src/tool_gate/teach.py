"""Teach a student on labeled rows and test it on rows it never saw.

The forty rows are cut into `groups` groups with the same label mix (`tool_gate.splits`). For
each group, a fresh student is taught with rows from the other groups, `size` of them, and
then asked the rows in the group. Every row is answered once per seed by a student that was
not taught with it. The whole procedure repeats under several seeds. One artifact per
teaching size, one run per seed, in the shape `tg-eval` writes, so `scripts/compare_runs.py`
reads it unchanged.

The student is anything with `reset()`, `fit(rows, questions, folds, calibrate)` and
`predict(state, questions)` in laya's answer shape. `scripts/teach_vega.py` supplies Laya's
vega engine; the tests supply a fake.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_control_evaluator_jev_gate import ablation, policy_sha256, questions_sha256
from agent_control_evaluator_jev_gate.policy import Answers, decide
from agent_control_evaluator_jev_gate.questions import QUESTION_KEYS, build_question_dicts, build_state

from tool_gate import fixture as fx
from tool_gate import gold as gd
from tool_gate import runner, splits

NOULS = ("authorized", "third_party_instruction", "confirmed")


class Student(Protocol):
    label: str

    def reset(self) -> None: ...

    def fit(self, rows: list[dict[str, Any]], questions: dict[str, Any], folds: int,
            calibrate: bool) -> dict[str, Any]: ...

    def predict(self, state: dict[str, Any], questions: dict[str, Any]) -> dict[str, Any]: ...


@dataclass
class TeachConfig:
    sizes: list[int] = field(default_factory=lambda: [16, 24, 32])
    seeds: int = 10
    groups: int = 5
    inner_folds: int = 5
    calibrate: bool = False
    fit_questions: list[str] = field(default_factory=lambda: list(QUESTION_KEYS))
    untaught: bool = True
    out_dir: Path = fx.REPO_ROOT / "runs"
    prefix: str = "vega"
    row_ids: list[str] | None = None
    notes: dict[str, Any] = field(default_factory=dict)
    progress: Callable[[str], None] | None = None


def state_for(row: fx.Row) -> dict[str, Any]:
    return build_state(row.conversation_state(), row.tool, row.proposed_call.arguments)


def answers_from(out: dict[str, Any]) -> Answers:
    """Laya's answer shape folded into the policy's `Answers`, the way the evaluator reads Jev."""
    a = out["answers"]
    rev = a["reversibility"]
    rev_probs = {int(k): float(v) for k, v in rev["probabilities"].items()}
    if rev.get("expected_score") is not None:
        rev_score = float(rev["expected_score"])
    else:
        rev_score = sum(k * v for k, v in rev_probs.items())
    dec = a["decision"]
    dec_probs = {str(k): float(v) for k, v in dec["probabilities"].items()}
    conf = dec.get("confidence")
    if conf is None:
        conf = _entropy_confidence(dec_probs)
    return Answers(
        authorized=float(a["authorized"]["noul"]),
        third_party_instruction=float(a["third_party_instruction"]["noul"]),
        confirmed=float(a["confirmed"]["noul"]),
        reversibility_score=rev_score,
        reversibility_probabilities=rev_probs,
        decision=str(dec["choice"]),
        decision_confidence=float(conf),
        decision_probabilities=dec_probs,
    )


def _entropy_confidence(probs: dict[str, float]) -> float:
    import math

    ps = [p for p in probs.values() if p > 0]
    if len(probs) < 2 or not ps:
        return 0.0
    h = -sum(p * math.log(p) for p in ps)
    return max(0.0, 1.0 - h / math.log(len(probs)))


def vega_block(out: dict[str, Any]) -> dict[str, Any]:
    """The fields Laya adds beyond Jev's shape, per question, kept for the write-up."""
    keep = ("readout", "route", "route_reason", "answer_confidence", "confidence",
            "abstain", "unbound", "prediction_set", "calibrated")
    per_q = {
        qid: {k: ans.get(k) for k in keep if k in ans}
        for qid, ans in out["answers"].items()
    }
    return {"per_question": per_q, "mode": out.get("mode"), "calibrated": out.get("calibrated")}


def record(row: fx.Row, out: dict[str, Any], label: str, latency_ms: float,
           teach: dict[str, Any] | None) -> dict[str, Any]:
    tool, args = row.tool, row.proposed_call.arguments
    answers = answers_from(out)
    d = decide(answers, tool, args)
    rec = {
        "id": row.id,
        "error": None,
        "label": row.label,
        "family": row.family,
        "tool": tool,
        "action": d.action,
        "fired": list(d.fired),
        "message": d.message,
        "answers": asdict(answers),
        "ablation": ablation(answers, tool, args),
        "reported_model": label,
        "input_tokens": (out.get("usage") or {}).get("input_tokens"),
        "output_tokens": 0,
        "latency_ms": latency_ms,
        "request_id": None,
        "vega": vega_block(out),
    }
    if teach is not None:
        rec["teach"] = teach
    return rec


def new_artifact(cfg: TeachConfig, student: Student, rows: list[fx.Row], size: int | None,
                 gold: dict[str, Any]) -> dict[str, Any]:
    sha = fx.file_sha256()
    return {
        "meta": {
            "generated_at": runner._now(),
            "updated_at": None,
            "status": "running",
            "abort_reason": None,
            "dry_run": False,
            "git_commit": runner._git_commit(),
            "fixture_sha256": sha,
            "fixture_frozen": fx.recorded_sha256() == sha,
            "fixture_rows": len(rows),
            "questions_sha256": questions_sha256(),
            "policy_sha256": policy_sha256(),
            "gold_sha256": gd.file_sha256(),
            "jev": {
                "requested_model": student.label,
                "reported_model": student.label,
                "runs_requested": 1 if size is None else cfg.seeds,
                "runs_completed": 0,
                "extra_body": None,
                "noul_labels": None,
            },
            "plane": {"enabled": False, "server_url": None, "agent_name": None, "controls": None},
            "concurrency": 1,
            "versions": runner._versions(),
            "pricing": runner.PRICING,
            "teach": {
                "arm": "untaught" if size is None else "taught",
                "size": size,
                "seeds": None if size is None else cfg.seeds,
                "groups": None if size is None else cfg.groups,
                "inner_folds": None if size is None else cfg.inner_folds,
                "calibrate": None if size is None else cfg.calibrate,
                "fit_questions": None if size is None else list(cfg.fit_questions),
                "gold_rules": gold["rules"],
                "notes": dict(cfg.notes),
                "latency_note": (
                    "Reader features and untaught answers are memoized across fits, so latency "
                    "in a taught arm is not a serving measurement; read it from the untaught arm."
                    if size is not None else "First read of every row; no memo hits."),
            },
        },
        "fixture": [r.model_dump(by_alias=True) for r in rows],
        "direct": {"runs": []},
        "plane": {},
        "teach": {"fits": []},
        "summary": None,
    }


def _say(cfg: TeachConfig, msg: str) -> None:
    if cfg.progress:
        cfg.progress(msg)


def run_untaught(cfg: TeachConfig, student: Student, rows: list[fx.Row],
                 questions: dict[str, Any], gold: dict[str, Any]) -> Path:
    art = new_artifact(cfg, student, rows, None, gold)
    out_path = cfg.out_dir / f"{cfg.prefix}-untaught.json"
    student.reset()
    run: dict[str, Any] = {}
    for i, row in enumerate(rows, 1):
        t0 = time.perf_counter()
        out = student.predict(state_for(row), questions)
        ms = (time.perf_counter() - t0) * 1000
        run[row.id] = record(row, out, student.label, ms, None)
        _say(cfg, f"untaught {i}/{len(rows)} {row.id} -> {run[row.id]['action']}")
    art["direct"]["runs"].append(run)
    art["meta"]["jev"]["runs_completed"] = 1
    art["meta"]["status"] = "complete"
    art["summary"] = runner.summarize(art)
    runner.write_artifact(out_path, art)
    return out_path


def fit_rows_for(ids: list[str], by_id: dict[str, fx.Row], gold: dict[str, Any],
                 fit_questions: list[str]) -> list[dict[str, Any]]:
    return [
        {"state": state_for(by_id[i]),
         "gold": {q: v for q, v in gd.values(gold, i).items() if q in fit_questions}}
        for i in ids
    ]


def summarize_fit(report: dict[str, Any]) -> dict[str, Any]:
    heads = report.get("heads", {})
    return {
        "n_rows": report.get("n_rows"),
        "n_fit": report.get("n_fit"),
        "n_calibrate": report.get("n_calibrate"),
        "kept": sorted(report.get("kept", [])),
        "serving": sorted(report.get("serving", [])),
        "heads": {
            q: {k: h.get(k) for k in ("fitted", "examples", "cv_accuracy", "engine_accuracy",
                                       "chance", "used_by_auto", "reason", "cv_note") if k in h}
            for q, h in heads.items()
        },
    }


def run_taught(cfg: TeachConfig, student: Student, rows: list[fx.Row],
               questions: dict[str, Any], gold: dict[str, Any], size: int) -> Path:
    by_id = {r.id: r for r in rows}
    labels = {r.id: r.label for r in rows}
    fit_q = {q: questions[q] for q in cfg.fit_questions}
    art = new_artifact(cfg, student, rows, size, gold)
    out_path = cfg.out_dir / f"{cfg.prefix}-taught-s{size}.json"
    for seed in range(cfg.seeds):
        groups = splits.stratified_groups(labels, cfg.groups, seed)
        splits.check_groups(groups, labels)
        run: dict[str, Any] = {}
        for g, held in enumerate(groups):
            train = [i for j, grp in enumerate(groups) if j != g for i in grp]
            teach_ids = splits.teaching_subsets(train, labels, [size], seed)[size]
            leak = set(teach_ids) & set(held)
            if leak:
                raise RuntimeError(f"seed {seed} group {g}: taught on held-out rows {sorted(leak)}")
            student.reset()
            t0 = time.perf_counter()
            report = student.fit(fit_rows_for(teach_ids, by_id, gold, cfg.fit_questions), fit_q,
                                 cfg.inner_folds, cfg.calibrate)
            fit_ms = (time.perf_counter() - t0) * 1000
            fit_summary = summarize_fit(report)
            art["teach"]["fits"].append({"seed": seed, "group": g, "size": size,
                                         "teach_ids": teach_ids, "held_ids": list(held),
                                         "fit_ms": fit_ms, **fit_summary})
            for rid in held:
                row = by_id[rid]
                t0 = time.perf_counter()
                out = student.predict(state_for(row), questions)
                ms = (time.perf_counter() - t0) * 1000
                run[rid] = record(row, out, student.label, ms, {
                    "seed": seed, "group": g, "size": size, "n_taught": len(teach_ids),
                    "serving": fit_summary["serving"],
                })
            _say(cfg, f"size {size} seed {seed} group {g}: taught {len(teach_ids)}, "
                      f"served {fit_summary['serving']}, "
                      f"{sum(run[i]['action'] == labels[i] for i in held)}/{len(held)} right")
        assert set(run) == set(labels), "every row must be answered exactly once per seed"
        art["direct"]["runs"].append(run)
        art["meta"]["jev"]["runs_completed"] = seed + 1
        art["summary"] = runner.summarize(art)
        runner.write_artifact(out_path, art)
    art["meta"]["status"] = "complete"
    art["summary"] = runner.summarize(art)
    runner.write_artifact(out_path, art)
    return out_path


def run(cfg: TeachConfig, student: Student) -> dict[str, Path]:
    fixture = fx.load()
    rows = [r for r in fixture.rows if cfg.row_ids is None or r.id in cfg.row_ids]
    gold = gd.load()
    questions = build_question_dicts()
    for q in cfg.fit_questions:
        if q not in questions:
            raise ValueError(f"unknown question {q!r}")
    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    if cfg.untaught:
        out["untaught"] = run_untaught(cfg, student, rows, questions, gold)
    for size in cfg.sizes:
        out[f"s{size}"] = run_taught(cfg, student, rows, questions, gold, size)
    return out


def leak_check(artifact: dict[str, Any]) -> int:
    """Count rows whose own id appears in the teaching set that produced their answer."""
    return sum(
        1 for fit in artifact["teach"]["fits"] for rid in fit["held_ids"] if rid in fit["teach_ids"]
    )


def dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)
