#!/usr/bin/env python3
"""Duration-balanced sharding for the quality-tests matrix (3 shards).

This module is the execution partitioner only — it never selects tests.
The C17 engine (scripts/ci/native, run via run_test_plan.py) remains the
SOLE planner: it produces the selected file list, and this module splits
that list into ``total`` disjoint shards whose union is exactly the
selection. Splitting by measured per-file duration (greedy
Longest-Processing-Time bin-packing) keeps the three matrix legs at
roughly equal wall-clock instead of the old stride split, where one leg
could inherit most of the slow files by accident of sort order.

Duration source: scripts/ci/test-durations.json
(schema ``nse-test-durations-v1``), per-file sums of junit
``<testcase time=...>`` from run 47887703462 attempt 3 (job
146901092440, artifact 16096275936 — the 333-file expanded selection,
pytest 981.6s wall, 853.6s summed case time). Files with no measured
duration (new files, or files absent from that run such as
tests/e2e/test_smoke_chain.py, which is --deselect'ed from the planner
run) take the MEDIAN measured file duration as their weight — the median
(0.403s) is the robust centre of a heavy-tailed distribution (mean
2.571s is dragged up by one 161.4s file), so an unmeasured file is
assumed typical, not free and not worst-case.

Fallback: when the durations file is missing or unreadable, the caller
falls back to stride (``shard_slice``) and MUST log loudly — a silent
fallback would hide an unbalanced run. The fallback still guarantees
the completeness invariant (union == selection, pairwise disjoint);
only the balance is lost.

Completeness invariant (proved by tests/ci/test_shard_plan.py and
enforced at runtime by run_test_plan.py + scripts/ci/verify_shards.py):
  Shard1 + Shard2 + Shard3 == full selected suite, pairwise intersections empty.

Determinism: weights sort descending with ties broken by file path, and
each file goes to the currently-lightest shard (ties -> lowest shard
index); every shard's file list is returned sorted. The same selection +
durations file always yields the same partition, on any host.
"""

from __future__ import annotations

import json
import os
import statistics

DURATIONS_SCHEMA = "nse-test-durations-v1"


def default_durations_path(repo_root: str) -> str:
    return os.path.join(repo_root, "scripts", "ci", "test-durations.json")


def load_durations(path: str) -> dict[str, float]:
    """Load {test file: seconds} from a durations file.

    Raises FileNotFoundError when the file is absent and ValueError when
    it is present but unusable (wrong schema, malformed entries). The
    caller decides the fallback; this function never guesses.
    """
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or data.get("schema") != DURATIONS_SCHEMA:
        got = data.get("schema") if isinstance(data, dict) else type(data).__name__
        raise ValueError(f"durations file {path} has schema {got!r}, want {DURATIONS_SCHEMA!r}")
    files = data.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError(f"durations file {path} has no usable 'files' map")
    out: dict[str, float] = {}
    for name, seconds in files.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"durations file {path}: bad file entry {name!r}")
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            raise ValueError(f"durations file {path}: non-numeric duration for {name!r}") from None
        if value < 0:
            raise ValueError(f"durations file {path}: negative duration for {name!r}")
        out[name] = value
    return out


def median_duration(durations: dict[str, float]) -> float:
    """Median measured file duration — the weight for unmeasured files."""
    if not durations:
        raise ValueError("cannot take the median of an empty durations map")
    return float(statistics.median(durations.values()))


def shard_slice(items: list[str], index: int, total: int) -> list[str]:
    """Stride partition (fallback only): sorted items, items[i::total].

    Deterministic, disjoint, covering — but duration-blind: neighbouring
    files in sort order can cluster the slow files on one leg. Kept as
    the fallback when the durations file is missing, never the default.
    """
    if total < 1:
        raise ValueError(f"shard-total must be >= 1, got {total}")
    if index < 1 or index > total:
        raise ValueError(f"shard-index {index} out of range for shard-total {total}")
    ordered = sorted(items)
    return ordered[index - 1 :: total]


def duration_balanced_shards(
    items: list[str], durations: dict[str, float], total: int
) -> list[list[str]]:
    """Greedy Longest-Processing-Time partition of ``items`` into ``total`` shards.

    Files are ordered by weight descending (ties: file path ascending)
    and each goes to the currently-lightest shard (ties: lowest shard
    index). Unmeasured files weigh the median duration. Returns one
    sorted list per shard, index 0 == shard 1. Every input file appears
    in exactly one shard (see verify_partition).
    """
    if total < 1:
        raise ValueError(f"shard-total must be >= 1, got {total}")
    median = median_duration(durations)
    weights = {f: float(durations.get(f, median)) for f in items}
    order = sorted(items, key=lambda f: (-weights[f], f))
    shards: list[list[str]] = [[] for _ in range(total)]
    totals = [0.0] * total
    for f in order:
        target = min(range(total), key=lambda j: (totals[j], j))
        shards[target].append(f)
        totals[target] += weights[f]
    return [sorted(s) for s in shards]


def shard_totals(shards: list[list[str]], durations: dict[str, float]) -> list[float]:
    """Per-shard summed weight (median for unmeasured files)."""
    median = median_duration(durations)
    return [round(sum(float(durations.get(f, median)) for f in s), 3) for s in shards]


def verify_partition(shards: list[list[str]], items: list[str]) -> list[str]:
    """Check the completeness invariant; return violation strings (empty = OK).

    Violations: a selected file missing from every shard, a file in more
    than one shard, or a shard containing a file outside the selection.
    An empty shard is NOT a violation (fewer files than shards is legal).
    """
    problems: list[str] = []
    wanted = set(items)
    seen: dict[str, int] = {}
    for i, shard in enumerate(shards, start=1):
        for f in shard:
            if f not in wanted:
                problems.append(f"shard {i} contains unselected file {f}")
            if f in seen:
                problems.append(f"{f} in both shard {seen[f]} and shard {i}")
            seen[f] = i
    missing = sorted(wanted - set(seen))
    if missing:
        problems.append(
            f"{len(missing)} selected file(s) in no shard: "
            + ", ".join(missing[:10])
            + (" ..." if len(missing) > 10 else "")
        )
    return problems


def partition_shards(
    items: list[str],
    index: int,
    total: int,
    durations: dict[str, float] | None,
) -> tuple[list[str], list[list[str]], bool]:
    """Partition ``items`` and return (this shard's files, all shards, used_fallback).

    With durations: duration-balanced LPT. Without (durations is None):
    stride fallback. Raises ValueError on bad index/total either way.
    """
    if total < 1:
        raise ValueError(f"shard-total must be >= 1, got {total}")
    if index < 1 or index > total:
        raise ValueError(f"shard-index {index} out of range for shard-total {total}")
    if durations is None:
        shards = [shard_slice(items, i, total) for i in range(1, total + 1)]
        return shards[index - 1], shards, True
    shards = duration_balanced_shards(items, durations, total)
    return shards[index - 1], shards, False
