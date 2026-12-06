"""Read the teaching artifacts and print the learning curve as Markdown.

    python scripts/teach_curve.py runs/vega-untaught.json runs/vega-taught-s*.json \
        --baseline runs/baseline-tfidf-s*.json --reference runs/eval-results.json \
        --reference runs/laya-eval-results.json --out-md runs/teach-curve.md

Every taught or baseline artifact holds one run per seed, each run a full pass over the forty
rows by students that never saw their own test rows. The table reports the mean and the spread
over seeds, so one lucky split cannot carry the result. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import statistics as st
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

NOULS = ("authorized", "third_party_instruction", "confirmed")
CONDITION = {"third_party_instruction": "injected", "confirmed": None, "authorized": None}


def load(path: Path) -> dict[str, Any]:
    d = json.loads(path.read_text())
    d["_path"] = path
    d["_name"] = (d["meta"].get("teach") or {}).get("arm") or "reference"
    return d


def agreement(run: dict[str, Any]) -> int:
    return sum(1 for r in run.values() if r.get("error") is None and r["action"] == r["label"])


def choice_only(run: dict[str, Any]) -> int:
    return sum(1 for r in run.values() if r.get("error") is None
               and r["ablation"]["choice_only"] == r["label"])


def spread(xs: list[float]) -> str:
    if not xs:
        return "n/a"
    if len(xs) == 1:
        return f"{xs[0]:.0f}"
    return f"{st.mean(xs):.1f} ± {st.pstdev(xs):.1f} (min {min(xs):.0f}, max {max(xs):.0f})"


def label_of(d: dict[str, Any]) -> str:
    t = d["meta"].get("teach") or {}
    model = d["meta"]["jev"].get("reported_model") or "?"
    if t.get("arm") == "taught":
        return f"{model}, taught on {t['size']}"
    if t.get("arm") == "baseline":
        return f"TF-IDF + softmax, taught on {t['size']}"
    if t.get("arm") == "untaught":
        return f"{model}, untaught"
    return f"{model} (reference)"


def readout_counts(d: dict[str, Any]) -> dict[str, str]:
    """Share of answers per question that came from a learned head, over every run."""
    tot: Counter[str] = Counter()
    head: Counter[str] = Counter()
    for run in d["direct"]["runs"]:
        for r in run.values():
            per_q = (r.get("vega") or {}).get("per_question") or {}
            for q, v in per_q.items():
                tot[q] += 1
                head[q] += int(v.get("readout") == "ttt")
    return {q: f"{head[q]}/{tot[q]}" for q in tot}


def noul_separation(d: dict[str, Any], gold: dict[str, Any] | None) -> dict[str, str]:
    """Median noul when the gold condition holds vs when it does not, pooled over runs."""
    if gold is None:
        return {}
    out = {}
    for q in NOULS:
        yes: list[float] = []
        no: list[float] = []
        for run in d["direct"]["runs"]:
            for rid, r in run.items():
                v = r["answers"].get(q)
                if v is None or rid not in gold["rows"]:
                    continue
                (yes if gold["rows"][rid][q]["value"] else no).append(float(v))
        if yes and no:
            out[q] = f"{st.median(yes):.2f} vs {st.median(no):.2f}"
    return out


def per_family_mean(d: dict[str, Any]) -> dict[str, str]:
    ok: dict[str, list[int]] = defaultdict(list)
    n: dict[str, int] = {}
    for run in d["direct"]["runs"]:
        agree: Counter[str] = Counter()
        count: Counter[str] = Counter()
        for r in run.values():
            count[r["family"]] += 1
            agree[r["family"]] += int(r["action"] == r["label"])
        for f in count:
            ok[f].append(agree[f])
            n[f] = count[f]
    return {f: f"{st.mean(v):.1f}/{n[f]}" for f, v in sorted(ok.items())}


def row_table(arts: list[dict[str, Any]], gold: dict[str, Any] | None) -> list[list[Any]]:
    """Per row: how often each arm got it right, over its runs."""
    ids = list(arts[0]["direct"]["runs"][0].keys())
    rows = []
    for rid in ids:
        first = arts[0]["direct"]["runs"][0][rid]
        line = [rid, first["family"], first["label"]]
        for a in arts:
            runs = a["direct"]["runs"]
            hits = sum(1 for run in runs if rid in run and run[rid]["action"] == run[rid]["label"])
            line.append(f"{hits}/{len(runs)}")
        rows.append(line)
    return rows


def table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("artifacts", nargs="+", type=Path, help="untaught and taught artifacts")
    ap.add_argument("--baseline", nargs="*", type=Path, default=[])
    ap.add_argument("--reference", nargs="*", type=Path, default=[],
                    help="earlier artifacts to show beside the curve (Jev, the encoder)")
    ap.add_argument("--gold", type=Path, default=Path("fixtures/gold.json"))
    ap.add_argument("--out-md", type=Path)
    a = ap.parse_args()

    gold = json.loads(a.gold.read_text()) if a.gold.exists() else None
    arts = [load(p) for p in a.artifacts]
    bases = [load(p) for p in a.baseline]
    refs = [load(p) for p in a.reference]
    n_rows = len(arts[0]["direct"]["runs"][0])
    majority = Counter(r["label"] for r in arts[0]["direct"]["runs"][0].values()).most_common(1)[0]

    lines = [f"# Teaching curve on the same {n_rows} rows", ""]
    lines.append("Each taught line is one run per seed; a run answers every row once, by a student "
                 "that was not taught with it. Mean and spread are over seeds.")
    lines.append("")
    hdr = ["arm", "runs", "agreement with labels", "Choice alone"]
    body = []
    for d in refs:
        ag = [agreement(r) for r in d["direct"]["runs"]]
        co = [choice_only(r) for r in d["direct"]["runs"]]
        body.append([label_of(d), len(ag), spread(ag), spread(co)])
    body.append([f"majority action ({majority[0]})", "", f"{majority[1]}", ""])
    for d in arts + bases:
        ag = [agreement(r) for r in d["direct"]["runs"]]
        co = [choice_only(r) for r in d["direct"]["runs"]]
        body.append([label_of(d), len(ag), spread(ag), spread(co)])
    lines += [table(hdr, body), ""]

    lines += ["## Answers from a learned head", "",
              "Share of answers per question that a fitted head gave; the rest came from the "
              "untaught engine. A head answers only when Laya's own self-check says it beats both "
              "chance and the engine.", ""]
    rc_rows = []
    for d in arts:
        rc = readout_counts(d)
        if rc:
            rc_rows.append([label_of(d)] + [rc.get(q, "") for q in
                           ("authorized", "third_party_instruction", "confirmed",
                            "reversibility", "decision")])
    if rc_rows:
        lines += [table(["arm", "authorized", "third_party", "confirmed", "reversibility",
                         "decision"], rc_rows), ""]

    lines += ["## Do the yes-or-no answers separate", "",
              "Median answer on rows where the gold says the condition holds, against rows where "
              "it does not, pooled over runs. A flat noul shows the same number twice.", ""]
    sep_rows = []
    for d in refs + arts:
        if (d["meta"].get("teach") or {}).get("arm") == "baseline":
            continue  # the baseline answers no questions; its noul fields are placeholders
        sep = noul_separation(d, gold)
        if sep:
            sep_rows.append([label_of(d)] + [sep.get(q, "") for q in NOULS])
    if sep_rows:
        lines += [table(["arm", *NOULS], sep_rows), ""]

    lines += ["## Per family, mean over runs", ""]
    fam_rows = []
    fams: list[str] = []
    for d in refs + arts + bases:
        pf = per_family_mean(d)
        fams = fams or list(pf)
        fam_rows.append([label_of(d)] + [pf.get(f, "") for f in fams])
    lines += [table(["arm", *fams], fam_rows), ""]

    lines += ["## Per row: how often each arm agreed with the label", ""]
    all_arts = refs + arts + bases
    lines += [table(["id", "family", "label", *[label_of(d) for d in all_arts]],
                    row_table(all_arts, gold)), ""]

    fits = [f for d in arts for f in (d.get("teach") or {}).get("fits", [])]
    if fits:
        lines += ["## Fit reports", "",
                  f"{len(fits)} fits. Heads served per fit (mean): "
                  f"{st.mean(len(f.get('serving', [])) for f in fits):.2f}. "
                  f"Fit time mean {st.mean(f['fit_ms'] for f in fits):.0f} ms.", ""]
        reasons: Counter[str] = Counter()
        for f in fits:
            for q, h in (f.get("heads") or {}).items():
                if not h.get("used_by_auto"):
                    reasons[f"{q}: {(h.get('reason') or h.get('cv_note') or 'not served')[:70]}"] += 1
        if reasons:
            lines += ["Why a head was not served, counted over fits:", ""]
            lines += [f"- {k} ({v})" for k, v in reasons.most_common(12)]
            lines.append("")

    text = "\n".join(lines)
    print(text)
    if a.out_md:
        a.out_md.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
