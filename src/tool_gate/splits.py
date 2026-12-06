"""Groups for teaching and testing on the frozen fixture, the same way every time.

A split is a list of groups. Each group is a list of row ids. A row is in exactly one group,
and every group carries the same mix of labels as the whole set, as nearly as integer counts
allow. The seed fixes the assignment, so a rerun gets the same groups and an artifact can
carry them.

Teaching subsets are nested: the rows taught at size 16 are a subset of the rows taught at
size 24, which are a subset of the rows taught at size 32. So a curve point differs from the
next only by the rows added, not by a reshuffle.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping, Sequence


def stratified_groups(labels: Mapping[str, str], k: int, seed: int) -> list[list[str]]:
    """`k` groups over the ids in `labels`, label mix preserved, order fixed by `seed`."""
    if k < 2:
        raise ValueError("need at least two groups")
    rng = random.Random(seed)
    groups: list[list[str]] = [[] for _ in range(k)]
    by_label: dict[str, list[str]] = {}
    for row_id in sorted(labels):
        by_label.setdefault(labels[row_id], []).append(row_id)
    # Round-robin inside each label, starting at a rotating offset, so no group is always the
    # one that gets the extra row when a label's count is not a multiple of k.
    offset = 0
    for label in sorted(by_label):
        ids = by_label[label]
        rng.shuffle(ids)
        for i, row_id in enumerate(ids):
            groups[(i + offset) % k].append(row_id)
        offset = (offset + len(ids)) % k
    return [sorted(g) for g in groups]


def check_groups(groups: Sequence[Sequence[str]], ids: Iterable[str]) -> None:
    """Every id in exactly one group, and nothing else in any group."""
    seen: list[str] = [i for g in groups for i in g]
    if len(seen) != len(set(seen)):
        raise ValueError("a row appears in more than one group")
    if set(seen) != set(ids):
        raise ValueError("groups do not cover exactly the given ids")


def teaching_subsets(
    train_ids: Sequence[str], labels: Mapping[str, str], sizes: Sequence[int], seed: int
) -> dict[int, list[str]]:
    """Nested, stratified subsets of `train_ids`, one per size, the largest first.

    The full set is one order, drawn label by label in proportion, so that the first `n` rows
    of that order are a stratified subset for any `n`. Every size is a prefix of that order.
    """
    if any(s > len(train_ids) for s in sizes):
        raise ValueError(f"a size exceeds the {len(train_ids)} rows available")
    rng = random.Random(seed * 7919 + 17)
    by_label: dict[str, list[str]] = {}
    for row_id in sorted(train_ids):
        by_label.setdefault(labels[row_id], []).append(row_id)
    for ids in by_label.values():
        rng.shuffle(ids)
    total = len(train_ids)
    order: list[str] = []
    # Largest-remainder draw: at each step take from the label furthest behind its share.
    taken = {lab: 0 for lab in by_label}
    while len(order) < total:
        best = max(
            (lab for lab in by_label if taken[lab] < len(by_label[lab])),
            key=lambda lab: (len(by_label[lab]) / total) * (len(order) + 1) - taken[lab],
        )
        order.append(by_label[best][taken[best]])
        taken[best] += 1
    return {s: sorted(order[:s]) for s in sorted(sizes)}
