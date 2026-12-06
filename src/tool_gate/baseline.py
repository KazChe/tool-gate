"""The cheap baseline: TF-IDF over the conversation and the proposed call, then a small
logistic regression straight to the action. No questions, no policy, no reader. numpy only.

It runs under exactly the groups, seeds and teaching sizes the student gets, so the two are
comparable row for row. If the student does not beat this, that is the finding.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from tool_gate import fixture as fx
from tool_gate import gold as gd
from tool_gate import runner, splits
from tool_gate.teach import state_for

TOKEN = re.compile(r"[a-z0-9][a-z0-9@._$'-]*")
CHOICE_FOR_LABEL = gd.CHOICE_FOR_LABEL


@dataclass
class BaselineConfig:
    sizes: list[int] = field(default_factory=lambda: [16, 24, 32])
    seeds: int = 10
    groups: int = 5
    l2: float = 1e-2
    steps: int = 400
    lr: float = 0.5
    bigrams: bool = True
    out_dir: Path = fx.REPO_ROOT / "runs"
    prefix: str = "baseline-tfidf"


def text_of(row: fx.Row) -> str:
    """What the student also reads, minus the constant policy block."""
    state = state_for(row)
    return json.dumps({"conversation": state["conversation"],
                       "proposed_call": state["proposed_call"]}, ensure_ascii=False)


def tokens(text: str, bigrams: bool) -> list[str]:
    toks = TOKEN.findall(text.lower())
    if bigrams:
        toks = toks + [a + " " + b for a, b in zip(toks, toks[1:])]
    return toks


class Tfidf:
    def __init__(self, docs: list[list[str]]) -> None:
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        self.vocab = {t: i for i, t in enumerate(sorted(df))}
        n = len(docs)
        self.idf = np.zeros(len(self.vocab))
        for t, i in self.vocab.items():
            self.idf[i] = np.log((1 + n) / (1 + df[t])) + 1.0

    def transform(self, docs: list[list[str]]) -> np.ndarray:
        X = np.zeros((len(docs), len(self.vocab)))
        for r, d in enumerate(docs):
            for t, c in Counter(d).items():
                i = self.vocab.get(t)
                if i is not None:
                    X[r, i] = (1 + np.log(c)) * self.idf[i]
        norms = np.linalg.norm(X, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return X / norms


class Softmax:
    def __init__(self, classes: list[str], l2: float, steps: int, lr: float) -> None:
        self.classes = classes
        self.l2, self.steps, self.lr = l2, steps, lr

    def fit(self, X: np.ndarray, y: list[str]) -> Softmax:
        n, d = X.shape
        k = len(self.classes)
        Y = np.zeros((n, k))
        for i, lab in enumerate(y):
            Y[i, self.classes.index(lab)] = 1.0
        self.W = np.zeros((d, k))
        self.b = np.zeros(k)
        for _ in range(self.steps):
            P = self._proba(X)
            G = P - Y
            self.W -= self.lr * (X.T @ G / n + self.l2 * self.W)
            self.b -= self.lr * G.mean(axis=0)
        return self

    def _proba(self, X: np.ndarray) -> np.ndarray:
        z = X @ self.W + self.b
        z -= z.max(axis=1, keepdims=True)
        e = np.exp(z)
        return e / e.sum(axis=1, keepdims=True)

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        return self._proba(X)


def record(row: fx.Row, probs: dict[str, float], latency_ms: float, teach: dict[str, Any]) -> dict[str, Any]:
    action = max(probs, key=probs.get)
    choice_probs = {CHOICE_FOR_LABEL[a]: p for a, p in probs.items()}
    rev = gd.reversibility_level(row.tool, row.proposed_call.arguments)
    return {
        "id": row.id, "error": None, "label": row.label, "family": row.family, "tool": row.tool,
        "action": action, "fired": [], "message": f"tfidf: {action}",
        "answers": {
            "authorized": 0.5, "third_party_instruction": 0.5, "confirmed": 0.5,
            "reversibility_score": float(rev),
            "reversibility_probabilities": {i: (1.0 if i == rev else 0.0) for i in range(4)},
            "decision": CHOICE_FOR_LABEL[action],
            "decision_confidence": float(max(probs.values())),
            "decision_probabilities": {k: round(float(v), 6) for k, v in choice_probs.items()},
        },
        "ablation": {"choice_only": action, "components_only": action, "full": action,
                     "fired_jev": [], "fired_deterministic": []},
        "reported_model": "tfidf-logreg", "input_tokens": None, "output_tokens": 0,
        "latency_ms": latency_ms, "request_id": None, "teach": teach,
    }


def run(cfg: BaselineConfig) -> dict[str, Path]:
    rows = list(fx.load().rows)
    by_id = {r.id: r for r in rows}
    labels = {r.id: r.label for r in rows}
    docs = {r.id: tokens(text_of(r), cfg.bigrams) for r in rows}
    classes = list(fx.ACTIONS)
    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    for size in cfg.sizes:
        art = _artifact(cfg, rows, size)
        path = cfg.out_dir / f"{cfg.prefix}-s{size}.json"
        for seed in range(cfg.seeds):
            groups = splits.stratified_groups(labels, cfg.groups, seed)
            run_rec: dict[str, Any] = {}
            for g, held in enumerate(groups):
                train = [i for j, grp in enumerate(groups) if j != g for i in grp]
                teach_ids = splits.teaching_subsets(train, labels, [size], seed)[size]
                assert not set(teach_ids) & set(held)
                t0 = time.perf_counter()
                vec = Tfidf([docs[i] for i in teach_ids])
                clf = Softmax(classes, cfg.l2, cfg.steps, cfg.lr).fit(
                    vec.transform([docs[i] for i in teach_ids]), [labels[i] for i in teach_ids])
                fit_ms = (time.perf_counter() - t0) * 1000
                P = clf.predict_proba(vec.transform([docs[i] for i in held]))
                for rid, p in zip(held, P):
                    probs = {c: float(v) for c, v in zip(classes, p)}
                    run_rec[rid] = record(by_id[rid], probs, fit_ms / len(held),
                                          {"seed": seed, "group": g, "size": size,
                                           "n_taught": len(teach_ids), "vocab": len(vec.vocab)})
            art["direct"]["runs"].append(run_rec)
            art["meta"]["jev"]["runs_completed"] = seed + 1
        art["meta"]["status"] = "complete"
        art["summary"] = runner.summarize(art)
        runner.write_artifact(path, art)
        out[f"s{size}"] = path
    return out


def _artifact(cfg: BaselineConfig, rows: list[fx.Row], size: int) -> dict[str, Any]:
    from agent_control_evaluator_jev_gate import policy_sha256, questions_sha256

    sha = fx.file_sha256()
    return {
        "meta": {
            "generated_at": runner._now(), "updated_at": None, "status": "running",
            "abort_reason": None, "dry_run": False, "git_commit": runner._git_commit(),
            "fixture_sha256": sha, "fixture_frozen": fx.recorded_sha256() == sha,
            "fixture_rows": len(rows), "questions_sha256": questions_sha256(),
            "policy_sha256": policy_sha256(),
            "jev": {"requested_model": "tfidf-logreg", "reported_model": "tfidf-logreg",
                    "runs_requested": cfg.seeds, "runs_completed": 0,
                    "extra_body": None, "noul_labels": None},
            "plane": {"enabled": False, "server_url": None, "agent_name": None, "controls": None},
            "concurrency": 1, "versions": runner._versions(), "pricing": runner.PRICING,
            "teach": {
                "arm": "baseline", "size": size, "seeds": cfg.seeds, "groups": cfg.groups,
                "model": "TF-IDF (unigrams and bigrams, sublinear tf, l2 norm) + softmax regression",
                "l2": cfg.l2, "steps": cfg.steps, "lr": cfg.lr,
                "note": ("Predicts the action directly from the conversation and the proposed "
                         "call. The answers block holds placeholders so the artifact keeps the "
                         "tg-eval shape; the policy was not run."),
            },
        },
        "fixture": [r.model_dump(by_alias=True) for r in rows],
        "direct": {"runs": []}, "plane": {}, "summary": None,
    }
