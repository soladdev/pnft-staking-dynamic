#!/usr/bin/env python3
"""Mathematical completeness gate for sharded quality-tests runs.

Recomputes the deterministic duration-balanced partition from the leg's
own plan.json and checks the leg's execution-manifest against it:

  1. the full partition covers the plan's selection exactly and the
     shards are pairwise disjoint (union == selection, intersections
     empty) — a file silently dropped by the partitioner fails here;
  2. this leg's manifest selected_tests are EXACTLY the files the plan
     assigns to its shard index — a leg that ran the wrong slice (wrong
     index, stale durations file, stride fallback where balanced was
     expected) fails here;
  3. the manifest's plan_digest matches the plan, and its recorded
     shard index/total match the arguments — a manifest from another leg
     or another run fails here.

CI placement: one step per quality-tests leg, ``if: always()`` (it must
run even when pytest failed — a bad partition plus a red suite must
both be visible), recorded as the ``shard_partition`` check, which the
final gate verdicts (ci_final_gate.py CHECKS). No ``if:`` guard may ever
skip this step on a subset of shards: a skipped gate is a silent pass.

Usage:
  python scripts/ci/verify_shards.py --plan <plan.json> --manifest <execution-manifest.json> \\
      --shard-index N --shard-total 3 [--durations <test-durations.json>]
  # partition-only dry run (no manifest to check against a leg):
  python scripts/ci/verify_shards.py --plan <plan.json> --shard-total 3
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import shard_plan


def _load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        obj = json.load(fh)
    if not isinstance(obj, dict):
        raise ValueError(f"{path} is not a JSON object")
    return obj


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", required=True, help="C17 plan.json for this run")
    ap.add_argument(
        "--manifest",
        default=None,
        help="execution-manifest.json for this leg (omit for partition-only check)",
    )
    ap.add_argument("--shard-index", type=int, default=1)
    ap.add_argument("--shard-total", type=int, default=3)
    ap.add_argument(
        "--durations",
        default=None,
        help="durations JSON (default: scripts/ci/test-durations.json)",
    )
    ap.add_argument(
        "--allow-stride-fallback",
        action="store_true",
        help="accept the stride fallback (durations file missing); without "
        "this flag a missing durations file fails the gate",
    )
    args = ap.parse_args(argv)
    problems: list[str] = []

    if args.shard_total < 1 or not 1 <= args.shard_index <= args.shard_total:
        print(
            f"[verify-shards] invalid shard args: index {args.shard_index} "
            f"of total {args.shard_total}",
            file=sys.stderr,
        )
        return 2
    try:
        plan = _load_json(args.plan)
    except (OSError, ValueError) as exc:
        print(f"[verify-shards] cannot load plan: {exc}", file=sys.stderr)
        return 2
    selected = [t["id"] for t in plan.get("selected_tests", [])]
    if not selected:
        print("[verify-shards] plan has no selected_tests", file=sys.stderr)
        return 2

    durations_path = args.durations or shard_plan.default_durations_path(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    )
    durations = None
    fallback = False
    try:
        durations = shard_plan.load_durations(durations_path)
    except (OSError, ValueError) as exc:
        fallback = True
        print(f"[verify-shards] WARNING: durations file unusable ({exc}) — stride fallback")
        if not args.allow_stride_fallback:
            problems.append(
                f"durations file {durations_path} missing/unreadable and "
                "--allow-stride-fallback not given"
            )

    try:
        shard_files, shards, used_fallback = shard_plan.partition_shards(
            selected, args.shard_index, args.shard_total, durations
        )
    except ValueError as exc:
        print(f"[verify-shards] partition failed: {exc}", file=sys.stderr)
        return 2
    if used_fallback != fallback:
        problems.append("internal mismatch between durations load and fallback flag")
    problems.extend(shard_plan.verify_partition(shards, selected))
    totals = (
        shard_plan.shard_totals(shards, durations)
        if durations is not None
        else [len(s) for s in shards]
    )
    mode = "stride-fallback" if used_fallback else "duration-balanced"

    manifest = None
    if args.manifest:
        try:
            manifest = _load_json(args.manifest)
        except (OSError, ValueError) as exc:
            print(f"[verify-shards] cannot load manifest: {exc}", file=sys.stderr)
            return 2
        if manifest.get("plan_digest") != plan.get("plan_digest"):
            problems.append("manifest plan_digest does not match plan.json")
        if manifest.get("shard_index") != args.shard_index:
            problems.append(
                f"manifest shard_index is {manifest.get('shard_index')}, "
                f"expected {args.shard_index}"
            )
        if manifest.get("shard_total") != args.shard_total:
            problems.append(
                f"manifest shard_total is {manifest.get('shard_total')}, "
                f"expected {args.shard_total}"
            )
        ran = manifest.get("selected_tests")
        if not isinstance(ran, list):
            problems.append("manifest selected_tests is not a list")
        elif sorted(ran) != sorted(shard_files):
            only_ran = sorted(set(ran) - set(shard_files))
            not_ran = sorted(set(shard_files) - set(ran))
            if only_ran:
                problems.append(
                    f"leg ran {len(only_ran)} file(s) outside its shard: "
                    + ", ".join(only_ran[:5])
                    + (" ..." if len(only_ran) > 5 else "")
                )
            if not_ran:
                problems.append(
                    f"leg did NOT run {len(not_ran)} file(s) of its shard: "
                    + ", ".join(not_ran[:5])
                    + (" ..." if len(not_ran) > 5 else "")
                )

    print(
        f"[verify-shards] mode={mode} selection={len(selected)} files "
        f"shards={[len(s) for s in shards]} totals={totals}"
    )
    if problems:
        print("[verify-shards] SHARD GATE: FAIL", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(
        f"[verify-shards] SHARD GATE: PASS — shard {args.shard_index}/{args.shard_total} "
        f"ran exactly its {len(shard_files)} assigned files; union == selection, "
        "shards pairwise disjoint"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
