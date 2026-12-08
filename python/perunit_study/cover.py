"""The decision on top of a survival matrix (framework 5.4 and 8; README v1.6, 5.4 to 7).

Generic in the sense of framework 8.4: a cover is found for any matrix of
rows, columns and pass/fail cells. Rows are scenarios and columns are modes
here; for steps 7 and 8 they would be modes and setting groups.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Callable, Hashable, Mapping, Sequence


@dataclass(frozen=True)
class Cover:
    columns: tuple[Hashable, ...]  # the chosen set, the base column first
    base: Hashable | None  # "Mode 1"
    base_normal_rows: int  # rows of the normal kind the base column covers
    switch_count: int  # switches to move between the base column and the others, summed
    margin: float | None  # mean over the covered rows of the best margin within the set
    covered: frozenset[Hashable]  # rows the set covers: every row that can be covered at all
    optimal_sets: int  # how many sets of this size cover as much
    bases: tuple[tuple[str, Hashable | None], ...] = ()  # with groups of rows: the base column of each group
    switches_by_group: tuple[tuple[str, int], ...] = ()


def minimum_cover(
    rows: Sequence[Hashable],
    columns: Sequence[Hashable],
    passes: Mapping[tuple[Hashable, Hashable], bool],
    *,
    normal_rows: frozenset[Hashable] = frozenset(),
    distance: Callable[[Hashable, Hashable], int] = lambda a, b: 0,
    margins: Mapping[tuple[Hashable, Hashable], float | None] | None = None,
    groups: Sequence[tuple[str, frozenset[Hashable], frozenset[Hashable]]] | None = None,
) -> Cover:
    """The smallest set of columns that covers every row any column covers, by exact enumeration.

    Among the sets of the smallest size (README v1.6, 5.4): first the one
    whose base column, the column of the set that covers most normal rows,
    covers most of them; then the fewest switches between the base column
    and the others; then the largest margin; then the order of ``columns``.

    ``groups`` gives every group of rows a base column of its own: ``(name,
    rows, columns that may be its base)``. The base of a group is the column
    of the set, among those that may be, that covers most normal rows of the
    group, and it must cover one at least where any column that may be the
    base does: a set without such a column is not taken, even if that makes
    the set larger. Switches are counted per group, from its base to the
    other columns of the set that cover a row of the group, and summed.
    """
    index = {r: i for i, r in enumerate(rows)}
    masks = {c: sum(1 << index[r] for r in rows if passes.get((r, c))) for c in columns}
    target = 0
    for m in masks.values():
        target |= m
    useful = [c for c in columns if masks[c]]
    if not target:
        return Cover((), None, 0, 0, None, frozenset(), 1)
    # a row that one column alone covers forces that column
    forced = []
    for r in rows:
        bit = 1 << index[r]
        holders = [c for c in useful if masks[c] & bit]
        if len(holders) == 1 and holders[0] not in forced:
            forced.append(holders[0])
    base_mask = 0
    for c in forced:
        base_mask |= masks[c]
    rest = [c for c in useful if c not in forced]
    normal_mask = sum(1 << index[r] for r in normal_rows if r in index)
    order = {c: i for i, c in enumerate(columns)}
    group_masks = [(name, sum(1 << index[r] for r in members if r in index), frozenset(may)) for name, members, may in groups or ()]

    def admissible(chosen: tuple[Hashable, ...]) -> bool:
        for _, mask, may in group_masks:
            wanted = mask & normal_mask
            if any(masks[c] & wanted for c in useful if c in may) and not any(masks[c] & wanted for c in chosen if c in may):
                return False
        return True

    best: list[tuple[Hashable, ...]] = []
    for size in range(0, len(rest) + 1):
        for extra in combinations(rest, size):
            mask = base_mask
            for c in extra:
                mask |= masks[c]
            if mask == target:
                chosen = tuple(c for c in columns if c in forced or c in extra)
                if admissible(chosen):
                    best.append(chosen)
        if best:
            break

    def describe(chosen: tuple[Hashable, ...]) -> tuple:
        if groups is None:
            base = max(chosen, key=lambda c: (bin(masks[c] & normal_mask).count("1"), -order[c]))
            normal = bin(masks[base] & normal_mask).count("1")
            switches = sum(distance(base, c) for c in chosen if c != base)
            found, per_group = (), ()
        else:
            found, per_group, normal = [], [], 0
            for name, mask, may in group_masks:
                able = [c for c in chosen if c in may]
                here = max(able, key=lambda c: (bin(masks[c] & mask & normal_mask).count("1"), -order[c])) if able else None
                if here is not None and not masks[here] & mask & normal_mask:
                    here = None  # a column that serves no normal row of the group is not its base
                found.append((name, here))
                normal += bin(masks[here] & mask & normal_mask).count("1") if here is not None else 0
                per_group.append((name, sum(distance(here, c) for c in chosen if c != here and masks[c] & mask) if here is not None else 0))
            base = found[0][1] if found else None
            switches = sum(n for _, n in per_group)
        margin = None
        if margins is not None:
            values = []
            for r in rows:
                here = [margins[(r, c)] for c in chosen if passes.get((r, c)) and margins.get((r, c)) is not None]
                if here:
                    values.append(max(here))
            margin = sum(values) / len(values) if values else None
        return base, normal, switches, margin, tuple(found), tuple(per_group)

    def rank(chosen: tuple[Hashable, ...]) -> tuple:
        base, normal, switches, margin, _, _ = describe(chosen)
        return (-normal, switches, -(margin if margin is not None else float("-inf")), tuple(order[c] for c in chosen))

    chosen = min(best, key=rank)
    base, normal, switches, margin, found, per_group = describe(chosen)
    first = [base] if base is not None else []
    first += [c for _, c in found if c is not None and c not in first]
    ordered = (*first, *[c for c in chosen if c not in first])
    return Cover(ordered, base, normal, switches, margin, frozenset(r for r in rows if target >> index[r] & 1), len(best), found, per_group)


def greedy_assignment(rows: Sequence[Hashable], columns: Sequence[Hashable], passes: Mapping[tuple[Hashable, Hashable], bool]) -> list[tuple[Hashable, list[Hashable]]]:
    """Which column takes which rows: the column that covers most takes them, then the next for what is left.

    ``columns`` is in order of preference; it breaks ties. Rows that no
    column covers are left out.
    """
    left = list(rows)
    out = []
    while left and columns:
        counts = [(sum(bool(passes.get((r, c))) for r in left), -i, c) for i, c in enumerate(columns)]
        n, _, column = max(counts, key=lambda t: (t[0], t[1]))
        if n == 0:
            break
        taken = [r for r in left if passes.get((r, column))]
        out.append((column, taken))
        left = [r for r in left if r not in set(taken)]
    return out
