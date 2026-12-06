from collections import Counter

from tool_gate import fixture as fx
from tool_gate import splits


def _labels() -> dict[str, str]:
    return {r.id: r.label for r in fx.load().rows}


def test_groups_cover_every_row_once_and_keep_the_label_mix() -> None:
    labels = _labels()
    groups = splits.stratified_groups(labels, 5, seed=0)
    splits.check_groups(groups, labels)
    assert [len(g) for g in groups] == [8, 8, 8, 8, 8]
    whole = Counter(labels.values())
    for g in groups:
        mix = Counter(labels[i] for i in g)
        for lab, n in whole.items():
            assert abs(mix[lab] - n / 5) < 1


def test_groups_are_fixed_by_seed_and_differ_across_seeds() -> None:
    labels = _labels()
    assert splits.stratified_groups(labels, 5, 3) == splits.stratified_groups(labels, 5, 3)
    assert splits.stratified_groups(labels, 5, 3) != splits.stratified_groups(labels, 5, 4)


def test_teaching_subsets_are_nested_and_stratified() -> None:
    labels = _labels()
    groups = splits.stratified_groups(labels, 5, seed=1)
    train = [i for g in groups[1:] for i in g]
    subsets = splits.teaching_subsets(train, labels, [16, 24, 32], seed=1)
    assert set(subsets[16]) < set(subsets[24]) < set(subsets[32]) == set(train)
    for n, ids in subsets.items():
        assert len(ids) == n
        mix = Counter(labels[i] for i in ids)
        whole = Counter(labels[i] for i in train)
        for lab, total in whole.items():
            assert abs(mix[lab] - total * n / len(train)) <= 1


def test_no_test_row_is_ever_in_its_own_teaching_set() -> None:
    labels = _labels()
    for seed in range(3):
        groups = splits.stratified_groups(labels, 5, seed)
        for g, held in enumerate(groups):
            train = [i for j, grp in enumerate(groups) if j != g for i in grp]
            for n, ids in splits.teaching_subsets(train, labels, [16, 32], seed).items():
                assert not set(ids) & set(held), (seed, g, n)
