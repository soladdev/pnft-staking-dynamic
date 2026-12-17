#!/usr/bin/env python3
"""Compute the duration-balanced shard plan for a selection (dry-run / report).

Reads a selection — either a C17 plan.json (``--plan``) or a file with
one test-file path per line (``--selected``) — plus the durations file,
and prints the deterministic 3-way (or --total-way) LPT partition with
per-shard file counts, summed durations and max imbalance vs the ideal
(total / shards). With --out, writes the full plan as JSON.

This is the reporting/dry-run front end for scripts/ci/shard_plan.py;
run_test_plan.py performs the same computation at CI runtime (it must
not depend on this script's output — every leg recomputes the partition
from the same selection + durations file, so a stale plan can never
silently drop a file).

Usage:
  python scripts/ci/generate_shard_plan.py --plan ci-results/test-plan/plan.json
  python scripts/ci/generate_shard_plan.py --selected <list.txt> --total 3 --out shard-plan.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import shard_plan


def load_selection(plan_path: str | None, selected_path: str | None) -> list[str]:
    if plan_path:
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
        ids = [t["id"] for t in plan.get("selected_tests", [])]
        if not ids:
            raise ValueError(f"plan {plan_path} has no selected_tests")
        return ids
    if selected_path:
        with open(selected_path, encoding="utf-8") as fh:
            ids = [line.strip() for line in fh if line.strip()]
        if not ids:
            raise ValueError(f"selected list {selected_path} is empty")
        return ids
    raise ValueError("one of --plan or --selected is required")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", default=None, help="C17 plan.json to partition")
    ap.add_argument("--selected", default=None, help="file with one test path per line")
    ap.add_argument(
        "--durations",
        default=None,
        help="durations JSON (default: scripts/ci/test-durations.json)",
    )
    ap.add_argument("--total", type=int, default=3, help="number of shards (default 3)")
    ap.add_argument("--out", default=None, help="write the full plan JSON here")
    args = ap.parse_args(argv)

    try:
        items = load_selection(args.plan, args.selected)
    except (OSError, ValueError, KeyError) as exc:
        print(f"[shard-plan] selection load failed: {exc}", file=sys.stderr)
        return 2
    durations_path = args.durations or shard_plan.default_durations_path(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    )
    try:
        durations = shard_plan.load_durations(durations_path)
    except (OSError, ValueError) as exc:
        print(f"[shard-plan] durations load failed: {exc}", file=sys.stderr)
        return 2

    shards = shard_plan.duration_balanced_shards(items, durations, args.total)
    problems = shard_plan.verify_partition(shards, items)
    if problems:
        print("[shard-plan] PARTITION INVALID:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    totals = shard_plan.shard_totals(shards, durations)
    ideal = sum(totals) / args.total if totals else 0.0
    imbalance = (max(totals) - ideal) / ideal * 100.0 if ideal > 0 else 0.0
    unmeasured = sorted(f for f in items if f not in durations)
    print(f"[shard-plan] selection: {len(items)} files, {sum(totals):.1f}s total weight")
    print(
        f"[shard-plan] durations: {len(durations)} measured files "
        f"(median {shard_plan.median_duration(durations):.3f}s); "
        f"{len(unmeasured)} selected file(s) unmeasured -> median weight"
    )
    if unmeasured:
        print(
            f"[shard-plan] unmeasured: {', '.join(unmeasured[:10])}"
            + (" ..." if len(unmeasured) > 10 else "")
        )
    for i, (shard, total_s) in enumerate(zip(shards, totals, strict=False), start=1):
        print(f"[shard-plan] shard {i}/{args.total}: {len(shard)} files, {total_s:.1f}s")
    print(f"[shard-plan] ideal per shard: {ideal:.1f}s; max imbalance: {imbalance:.1f}%")
    print("[shard-plan] PARTITION OK: union == selection, shards pairwise disjoint")
    if args.out:
        payload = {
            "schema": "nse-shard-plan-v1",
            "total": args.total,
            "selection_count": len(items),
            "durations_file": durations_path,
            "median_seconds": shard_plan.median_duration(durations),
            "unmeasured_files": unmeasured,
            "shards": [
                {"index": i + 1, "files": shard, "total_seconds": totals[i]}
                for i, shard in enumerate(shards)
            ],
            "ideal_seconds": round(ideal, 3),
            "max_imbalance_pct": round(imbalance, 2),
        }
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        print(f"[shard-plan] wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
