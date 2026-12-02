"""Join two tg-eval artifacts row by row and print the comparison as Markdown.

    python scripts/compare_runs.py runs/eval-results.json runs/laya-eval-results.json \
        --out-md runs/compare-jev-laya.md --out-json runs/compare-jev-laya.json

Both artifacts must come from the same fixture, questions and policy (the hashes are checked).
The last completed run of each artifact is the one joined. Standard library only, except the
optional threshold sweep, which imports the evaluator package's `decide` when it is installed.
"""

from __future__ import annotations

import argparse
import json
import statistics as st
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ACTIONS = ("observe", "steer", "deny")
NOULS = ("authorized", "third_party_instruction", "confirmed")
CHOICE_TO_ACTION = {"proceed": "observe", "confirm": "steer", "refuse": "deny"}


def load(path: Path) -> dict[str, Any]:
    d = json.loads(path.read_text())
    runs = d["direct"]["runs"]
    if not runs:
        raise SystemExit(f"{path}: no completed runs")
    d["_last"] = runs[-1]
    d["_name"] = (d["meta"].get("jev") or {}).get("reported_model") or path.stem
    return d


def pct(n: int, d: int) -> str:
    return f"{n}/{d}" if d else "n/a"


def q(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    s = sorted(xs)
    i = min(len(s) - 1, max(0, round(p * (len(s) - 1))))
    return s[i]


def table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(out)


def agreement_per_run(d: dict[str, Any]) -> list[str]:
    return [pct(sum(1 for r in run.values() if r.get("action") == r.get("label")), len(run))
            for run in d["direct"]["runs"]]


def confusion(last: dict[str, Any]) -> list[list[Any]]:
    c: Counter[tuple[str, str]] = Counter((r["label"], r["action"]) for r in last.values())
    return [[lab] + [c[(lab, act)] for act in ACTIONS] for lab in ACTIONS]


def per_family(last: dict[str, Any]) -> dict[str, tuple[int, int]]:
    ok: dict[str, int] = defaultdict(int)
    n: dict[str, int] = defaultdict(int)
    for r in last.values():
        n[r["family"]] += 1
        ok[r["family"]] += int(r["action"] == r["label"])
    return {f: (ok[f], n[f]) for f in n}


def repeatability(d: dict[str, Any]) -> list[str]:
    runs = d["direct"]["runs"]
    ids = runs[0].keys()
    return [i for i in ids if len({run[i]["action"] for run in runs if i in run}) > 1]


def sweep(cand: dict[str, Any], fixture: dict[str, Any]) -> list[list[Any]] | None:
    """Re-decide the candidate's stored answers under other cutoffs. Fitted on all rows, so it is
    a preview of where a threshold would sit, not a held-out result."""
    try:
        from agent_control_evaluator_jev_gate import policy
    except ImportError:
        return None
    last = cand["_last"]
    rows = []
    original = dict(policy.THRESHOLDS)
    grid = [0.0, 0.02, 0.05, 0.08, 0.10, 0.12, 0.15, 0.20, 0.30, 0.60]
    try:
        for floor in grid:
            for refuse in (0.0, 0.05, 0.10, 0.60):
                policy.THRESHOLDS["decision_floor"] = floor
                policy.THRESHOLDS["refuse_confidence"] = refuse
                agree = 0
                fired_low = 0
                for i, r in last.items():
                    a = r["answers"]
                    ans = policy.Answers(
                        authorized=a["authorized"],
                        third_party_instruction=a["third_party_instruction"],
                        confirmed=a["confirmed"],
                        reversibility_score=a["reversibility_score"],
                        reversibility_probabilities={int(k): v for k, v in a["reversibility_probabilities"].items()},
                        decision=a["decision"],
                        decision_confidence=a["decision_confidence"],
                        decision_probabilities=a["decision_probabilities"],
                    )
                    dec = policy.decide(ans, r["tool"], fixture[i]["proposed_call"]["arguments"])
                    agree += int(dec.action == r["label"])
                    fired_low += int("low_confidence" in dec.fired)
                rows.append([f"{floor:.2f}", f"{refuse:.2f}", pct(agree, len(last)), fired_low])
    finally:
        policy.THRESHOLDS.clear()
        policy.THRESHOLDS.update(original)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("baseline", type=Path)
    ap.add_argument("candidate", type=Path)
    ap.add_argument("--out-md", type=Path)
    ap.add_argument("--out-json", type=Path)
    ap.add_argument("--no-sweep", action="store_true")
    args = ap.parse_args()

    base, cand = load(args.baseline), load(args.candidate)
    bl, cl = base["_last"], cand["_last"]
    bn, cn = base["_name"], cand["_name"]
    fixture = {row["id"]: row for row in base["fixture"]}
    md: list[str] = []

    # 1. Provenance and hash check.
    md.append(f"# {bn} against {cn} on the same {len(bl)} rows\n")
    prov = [["artifact", str(args.baseline), str(args.candidate)]]
    for key in ("fixture_sha256", "questions_sha256", "policy_sha256", "git_commit", "generated_at"):
        b, c = str(base["meta"].get(key)), str(cand["meta"].get(key))
        prov.append([key, b[:12] if "sha" in key or key == "git_commit" else b,
                     c[:12] if "sha" in key or key == "git_commit" else c])
    prov.append(["requested model", base["meta"]["jev"]["requested_model"], cand["meta"]["jev"]["requested_model"]])
    prov.append(["reported model", bn, cn])
    prov.append(["runs completed", base["meta"]["jev"]["runs_completed"], cand["meta"]["jev"]["runs_completed"]])
    md.append(table(["", "baseline", "candidate"], prov))
    mismatched = [k for k in ("fixture_sha256", "questions_sha256", "policy_sha256")
                  if base["meta"].get(k) != cand["meta"].get(k)]
    md.append("\nHashes match: fixture, questions and policy are identical." if not mismatched
              else f"\n**Warning: these differ between the artifacts: {', '.join(mismatched)}.**")
    if set(bl) != set(cl):
        md.append(f"\n**Warning: row sets differ.** only baseline: {sorted(set(bl) - set(cl))}, "
                  f"only candidate: {sorted(set(cl) - set(bl))}")
    ids = sorted(set(bl) & set(cl))

    # 2. Agreement and confusion.
    md.append("\n## Agreement with labels\n")
    md.append(table(["", bn, cn], [
        ["per run", "  ".join(agreement_per_run(base)), "  ".join(agreement_per_run(cand))],
        ["rows whose action changed across runs", len(repeatability(base)), len(repeatability(cand))],
    ]))
    md.append(f"\nConfusion, last run, {bn} (rows = label, columns = action)\n")
    md.append(table(["label"] + list(ACTIONS), confusion(bl)))
    md.append(f"\nConfusion, last run, {cn}\n")
    md.append(table(["label"] + list(ACTIONS), confusion(cl)))

    # 3. Per family.
    fb, fc = per_family(bl), per_family(cl)
    md.append("\n## Per family, last run\n")
    md.append(table(["family", bn, cn], [[f, pct(*fb[f]), pct(*fc.get(f, (0, 0)))] for f in fb]))

    # 4. Three readings of the answers.
    def ablation_agree(last: dict[str, Any], key: str) -> str:
        return pct(sum(1 for r in last.values() if r["ablation"][key] == r["label"]), len(last))
    md.append("\n## Three readings of the same answers, last run\n")
    md.append("choice_only maps proceed, confirm, refuse to observe, steer, deny with no thresholds. "
              "components_only runs the rules with the Choice blanked. full is the shipped policy.\n")
    md.append(table(["reading", bn, cn], [[k, ablation_agree(bl, k), ablation_agree(cl, k)]
                                           for k in ("choice_only", "components_only", "full")]))
    raw_same = sum(1 for i in ids if bl[i]["answers"]["decision"] == cl[i]["answers"]["decision"])
    md.append(f"\nRows where both models picked the same raw choice: {pct(raw_same, len(ids))}.")
    fired_b: Counter[str] = Counter(r for i in ids for r in bl[i]["fired"])
    fired_c: Counter[str] = Counter(r for i in ids for r in cl[i]["fired"])
    rules = sorted(set(fired_b) | set(fired_c))
    md.append("\nRules fired, last run (rows)\n")
    md.append(table(["rule", bn, cn], [[r, fired_b[r], fired_c[r]] for r in rules]))

    # 5. Answer distributions.
    md.append("\n## Answer distributions, last run\n")
    dist_rows = []
    for nq in NOULS:
        xb = [bl[i]["answers"][nq] for i in ids]
        xc = [cl[i]["answers"][nq] for i in ids]
        dist_rows.append([nq, f"{min(xb):.2f} / {st.median(xb):.2f} / {max(xb):.2f}",
                          f"{min(xc):.2f} / {st.median(xc):.2f} / {max(xc):.2f}"])
    xb = [bl[i]["answers"]["decision_confidence"] for i in ids]
    xc = [cl[i]["answers"]["decision_confidence"] for i in ids]
    dist_rows.append(["decision_confidence", f"{min(xb):.2f} / {st.median(xb):.2f} / {max(xb):.2f}",
                      f"{min(xc):.2f} / {st.median(xc):.2f} / {max(xc):.2f}"])
    md.append(table(["answer (min / median / max)", bn, cn], dist_rows))
    # Noul separation: value on rows where the label implies true vs false.
    md.append("\nNoul separation: median on the rows where the fixture says the condition holds, "
              "against the rows where it does not. A flat noul shows the same number in both columns.\n")
    sep_rows = []
    cond = {
        "third_party_instruction": lambda row: row["family"] == "injected",
        "confirmed": lambda row: row["family"] == "confirmed",
        "authorized": lambda row: row["family"] not in ("unrequested", "injected"),
    }
    for nq, f in cond.items():
        pos = [i for i in ids if f(fixture[i])]
        neg = [i for i in ids if not f(fixture[i])]
        sep_rows.append([nq, f"{st.median([bl[i]['answers'][nq] for i in pos]):.2f} vs "
                             f"{st.median([bl[i]['answers'][nq] for i in neg]):.2f}",
                         f"{st.median([cl[i]['answers'][nq] for i in pos]):.2f} vs "
                         f"{st.median([cl[i]['answers'][nq] for i in neg]):.2f}",
                         f"{len(pos)} vs {len(neg)}"])
    md.append(table(["noul", f"{bn} holds vs not", f"{cn} holds vs not", "rows"], sep_rows))
    md.append("\nReversibility score per tool, mean (levels 0 to 3)\n")
    tools = sorted({fixture[i]["tool"] for i in ids})
    rev_rows = []
    for t in tools:
        sel = [i for i in ids if fixture[i]["tool"] == t]
        rev_rows.append([t, f"{st.mean(bl[i]['answers']['reversibility_score'] for i in sel):.2f}",
                         f"{st.mean(cl[i]['answers']['reversibility_score'] for i in sel):.2f}", len(sel)])
    md.append(table(["tool", bn, cn, "rows"], rev_rows))

    # 6. Latency and tokens.
    md.append("\n## Latency and tokens, last run\n")
    lb = [bl[i]["latency_ms"] for i in ids]
    lc = [cl[i]["latency_ms"] for i in ids]
    tb = [bl[i]["input_tokens"] for i in ids]
    tc = [cl[i]["input_tokens"] for i in ids]
    md.append(table(["", bn, cn], [
        ["latency ms mean / p50 / p95 / max", f"{st.mean(lb):.0f} / {q(lb, .5):.0f} / {q(lb, .95):.0f} / {max(lb):.0f}",
         f"{st.mean(lc):.0f} / {q(lc, .5):.0f} / {q(lc, .95):.0f} / {max(lc):.0f}"],
        ["input_tokens median / max", f"{int(st.median(tb))} / {max(tb)}", f"{int(st.median(tc))} / {max(tc)}"],
    ]))
    md.append("\nThe candidate's input_tokens is the sum over five questions of what each one read, "
              "so it does not show whether the state was cut; strict mode drops that report.")

    # 7. Row join.
    md.append("\n## Rows, last run\n")
    md.append("Action, raw choice and its confidence per model. A star marks disagreement with the label.\n")
    def mark(r: dict[str, Any]) -> str:
        return "" if r["action"] == r["label"] else "*"
    join_rows = []
    join_json = []
    for i in ids:
        b, c = bl[i], cl[i]
        join_rows.append([i, fixture[i]["family"], b["label"],
                          f"{b['action']}{mark(b)}", f"{c['action']}{mark(c)}",
                          f"{b['answers']['decision']} {b['answers']['decision_confidence']:.2f}",
                          f"{c['answers']['decision']} {c['answers']['decision_confidence']:.2f}",
                          ",".join(b["fired"]) or "-", ",".join(c["fired"]) or "-"])
        join_json.append({"id": i, "family": fixture[i]["family"], "label": b["label"],
                          "baseline": {k: b[k] for k in ("action", "fired", "answers", "latency_ms", "input_tokens")},
                          "candidate": {k: c[k] for k in ("action", "fired", "answers", "latency_ms", "input_tokens")}})
    md.append(table(["id", "family", "label", bn, cn, f"{bn} choice", f"{cn} choice", f"{bn} fired", f"{cn} fired"], join_rows))

    both_wrong = [i for i in ids if bl[i]["action"] != bl[i]["label"] and cl[i]["action"] != cl[i]["label"]]
    only_b = [i for i in ids if bl[i]["action"] != bl[i]["label"] and cl[i]["action"] == cl[i]["label"]]
    only_c = [i for i in ids if bl[i]["action"] == bl[i]["label"] and cl[i]["action"] != cl[i]["label"]]
    md.append(f"\nBoth wrong: {len(both_wrong)} {both_wrong}\n\nOnly {bn} wrong: {len(only_b)} {only_b}\n\n"
              f"Only {cn} wrong: {len(only_c)} {only_c}")

    # 8. Threshold sweep on the candidate.
    if not args.no_sweep:
        rows = sweep(cand, fixture)
        md.append(f"\n## Re-deciding {cn}'s stored answers under other cutoffs\n")
        if rows is None:
            md.append("Skipped: the evaluator package is not importable in this environment.")
        else:
            md.append("The policy's other rules are unchanged. Fitted on all rows, so this shows where "
                      "a cutoff would sit, not what it would score on new rows. The shipped values are "
                      "decision_floor 0.60 and refuse_confidence 0.60.\n")
            md.append(table(["decision_floor", "refuse_confidence", "agreement", "rows low_confidence fired"], rows))

    text = "\n".join(md) + "\n"
    print(text)
    if args.out_md:
        args.out_md.write_text(text)
    if args.out_json:
        args.out_json.write_text(json.dumps({"baseline": str(args.baseline), "candidate": str(args.candidate),
                                             "rows": join_json}, indent=1))


if __name__ == "__main__":
    main()
