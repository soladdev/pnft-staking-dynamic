"""Unit + CLI tests for duration-balanced sharding (scripts/ci/shard_plan.py,
scripts/ci/verify_shards.py, scripts/ci/generate_shard_plan.py).

Pure and fast: no native engine build, no pytest subprocess runs. The
mathematical completeness gate lives here — union == selection and
pairwise intersections empty — so a partition regression fails locally
before it can reach CI.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "ci"))

import generate_shard_plan as gsp
import shard_plan
import verify_shards

REPO = Path(__file__).resolve().parents[2]
DURATIONS_PATH = REPO / "scripts" / "ci" / "test-durations.json"


def _digest(selected: list[str]) -> str:
    body = {"selected_tests": [{"id": f} for f in sorted(selected)]}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def _plan_file(tmp_path: Path, selected: list[str]) -> Path:
    plan = {
        "selected_tests": [{"id": f, "reason": ["test_changed"]} for f in selected],
        "plan_digest": _digest(selected),
    }
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(plan), encoding="utf-8")
    return p


def _manifest_file(
    tmp_path: Path,
    shard_files: list[str],
    index: int,
    total: int,
    plan_digest: str,
) -> Path:
    manifest = {
        "selected_tests": sorted(shard_files),
        "plan_digest": plan_digest,
        "shard_index": index,
        "shard_total": total,
    }
    p = tmp_path / "execution-manifest.json"
    p.write_text(json.dumps(manifest), encoding="utf-8")
    return p


# ----------------------------------------------------------------------
# Durations file
# ----------------------------------------------------------------------
def test_checked_in_durations_file_loads_and_is_self_consistent() -> None:
    """The checked-in durations file parses, matches its schema, and its
    stats agree with its entries (a stale/hand-edited file fails here)."""
    durations = shard_plan.load_durations(str(DURATIONS_PATH))
    assert len(durations) == 332
    assert all(v >= 0 for v in durations.values())
    raw = json.loads(DURATIONS_PATH.read_text(encoding="utf-8"))
    assert raw["schema"] == shard_plan.DURATIONS_SCHEMA
    assert raw["stats"]["files"] == len(durations)
    assert raw["stats"]["total_seconds"] == pytest.approx(sum(durations.values()), abs=0.5)
    assert raw["stats"]["median_seconds"] == pytest.approx(
        shard_plan.median_duration(durations), abs=0.001
    )
    assert raw["stats"]["max_file"] == max(durations, key=durations.get)
    # The known heavyweight from attempt 3 anchors the file to its source.
    assert durations["tests/unit/test_a2_data_lineage_bounded.py"] == pytest.approx(161.4, abs=0.5)


def test_load_durations_rejects_bad_schema_and_negative_values(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema": "other", "files": {"a.py": 1.0}}), encoding="utf-8")
    with pytest.raises(ValueError):
        shard_plan.load_durations(str(bad))
    neg = tmp_path / "neg.json"
    neg.write_text(
        json.dumps({"schema": "nse-test-durations-v1", "files": {"a.py": -1.0}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        shard_plan.load_durations(str(neg))
    with pytest.raises(FileNotFoundError):
        shard_plan.load_durations(str(tmp_path / "missing.json"))


def test_median_weight_rule_for_unmeasured_files() -> None:
    """A file with no measured duration weighs the median — not zero
    (which would under-load its shard) and not the max."""
    durations = {"a.py": 1.0, "b.py": 2.0, "c.py": 100.0}
    assert shard_plan.median_duration(durations) == 2.0
    shards = shard_plan.duration_balanced_shards(["a.py", "new.py"], durations, 2)
    totals = shard_plan.shard_totals(shards, durations)
    # new.py weighs 2.0 (median); a.py weighs 1.0.
    assert sorted(totals) == [1.0, 2.0]


# ----------------------------------------------------------------------
# LPT partition: completeness + balance + determinism
# ----------------------------------------------------------------------
def test_lpt_partition_is_complete_disjoint_and_deterministic() -> None:
    durations = shard_plan.load_durations(str(DURATIONS_PATH))
    # The attempt-3 selection: the 332 measured files plus the smoke
    # chain file, which has no measurement and takes the median weight.
    items = [*sorted(durations), "tests/e2e/test_smoke_chain.py"]
    shards = shard_plan.duration_balanced_shards(items, durations, 3)
    assert shard_plan.verify_partition(shards, items) == []
    assert sorted(f for s in shards for f in s) == sorted(items)
    assert shard_plan.duration_balanced_shards(items, durations, 3) == shards
    totals = shard_plan.shard_totals(shards, durations)
    ideal = sum(totals) / 3
    imbalance = (max(totals) - ideal) / ideal * 100
    assert imbalance < 5.0, f"imbalanced shards: {totals}"
    counts = [len(s) for s in shards]
    assert counts == [104, 115, 114]
    assert totals == pytest.approx([284.7, 284.7, 284.7], abs=0.5)
    # The 161.4s heavyweight cannot share a shard with another heavy
    # file: its shard holds the fewest files.
    heavy_shard = next(
        i for i, s in enumerate(shards) if "tests/unit/test_a2_data_lineage_bounded.py" in s
    )
    assert counts[heavy_shard] == min(counts)


def test_verify_partition_catches_missing_duplicate_and_extra() -> None:
    items = ["a.py", "b.py", "c.py"]
    assert shard_plan.verify_partition([["a.py"], ["b.py"], ["c.py"]], items) == []
    missing = shard_plan.verify_partition([["a.py"], ["b.py"], []], items)
    assert any("in no shard" in p and "c.py" in p for p in missing)
    dup = shard_plan.verify_partition([["a.py", "b.py"], ["b.py"], ["c.py"]], items)
    assert any("both shard" in p for p in dup)
    extra = shard_plan.verify_partition([["a.py"], ["b.py"], ["c.py", "z.py"]], items)
    assert any("unselected file z.py" in p for p in extra)


def test_partition_shards_fallback_is_stride_and_complete() -> None:
    items = [f"tests/unit/test_{c}.py" for c in "abcdefg"]
    shard, all_shards, used_fallback = shard_plan.partition_shards(items, 1, 3, None)
    assert used_fallback is True
    assert shard == ["tests/unit/test_a.py", "tests/unit/test_d.py", "tests/unit/test_g.py"]
    assert shard_plan.verify_partition(all_shards, items) == []
    _, _, used = shard_plan.partition_shards(items, 1, 3, {"a.py": 1.0})
    assert used is False


# ----------------------------------------------------------------------
# verify_shards.py gate
# ----------------------------------------------------------------------
def test_verify_shards_passes_on_exact_leg_manifest(tmp_path: Path) -> None:
    durations = {"a.py": 10.0, "b.py": 6.0, "c.py": 5.0, "d.py": 1.0}
    dpath = tmp_path / "durations.json"
    dpath.write_text(
        json.dumps({"schema": "nse-test-durations-v1", "files": durations}),
        encoding="utf-8",
    )
    selected = ["a.py", "b.py", "c.py", "d.py"]
    plan = _plan_file(tmp_path, selected)
    shards = shard_plan.duration_balanced_shards(selected, durations, 2)
    manifest = _manifest_file(tmp_path, shards[0], 1, 2, _digest(selected))
    rc = verify_shards.main(
        [
            "--plan",
            str(plan),
            "--manifest",
            str(manifest),
            "--shard-index",
            "1",
            "--shard-total",
            "2",
            "--durations",
            str(dpath),
        ]
    )
    assert rc == 0


def test_verify_shards_fails_when_leg_drops_a_file(tmp_path: Path) -> None:
    durations = {"a.py": 10.0, "b.py": 6.0, "c.py": 5.0, "d.py": 1.0}
    dpath = tmp_path / "durations.json"
    dpath.write_text(
        json.dumps({"schema": "nse-test-durations-v1", "files": durations}),
        encoding="utf-8",
    )
    selected = ["a.py", "b.py", "c.py", "d.py"]
    plan = _plan_file(tmp_path, selected)
    shards = shard_plan.duration_balanced_shards(selected, durations, 2)
    # Leg 1 silently drops one of its files: the gate must fail.
    manifest = _manifest_file(tmp_path, shards[0][:-1], 1, 2, _digest(selected))
    rc = verify_shards.main(
        [
            "--plan",
            str(plan),
            "--manifest",
            str(manifest),
            "--shard-index",
            "1",
            "--shard-total",
            "2",
            "--durations",
            str(dpath),
        ]
    )
    assert rc == 1


def test_verify_shards_fails_on_digest_mismatch_and_wrong_index(tmp_path: Path) -> None:
    durations = {"a.py": 10.0, "b.py": 6.0}
    dpath = tmp_path / "durations.json"
    dpath.write_text(
        json.dumps({"schema": "nse-test-durations-v1", "files": durations}),
        encoding="utf-8",
    )
    selected = ["a.py", "b.py"]
    plan = _plan_file(tmp_path, selected)
    shards = shard_plan.duration_balanced_shards(selected, durations, 2)
    manifest = _manifest_file(tmp_path, shards[0], 1, 2, _digest(selected))
    # Wrong shard index in the args: manifest says 1, args say 2.
    rc = verify_shards.main(
        [
            "--plan",
            str(plan),
            "--manifest",
            str(manifest),
            "--shard-index",
            "2",
            "--shard-total",
            "2",
            "--durations",
            str(dpath),
        ]
    )
    assert rc == 1
    # Tampered digest in the manifest.
    tampered = json.loads(manifest.read_text(encoding="utf-8"))
    tampered["plan_digest"] = "0" * 64
    manifest.write_text(json.dumps(tampered), encoding="utf-8")
    rc = verify_shards.main(
        [
            "--plan",
            str(plan),
            "--manifest",
            str(manifest),
            "--shard-index",
            "1",
            "--shard-total",
            "2",
            "--durations",
            str(dpath),
        ]
    )
    assert rc == 1


def test_verify_shards_partition_only_mode(tmp_path: Path) -> None:
    durations = {"a.py": 10.0, "b.py": 6.0, "c.py": 5.0}
    dpath = tmp_path / "durations.json"
    dpath.write_text(
        json.dumps({"schema": "nse-test-durations-v1", "files": durations}),
        encoding="utf-8",
    )
    plan = _plan_file(tmp_path, ["a.py", "b.py", "c.py"])
    rc = verify_shards.main(
        [
            "--plan",
            str(plan),
            "--shard-total",
            "3",
            "--durations",
            str(dpath),
        ]
    )
    assert rc == 0


def test_verify_shards_fails_without_durations_unless_flagged(tmp_path: Path) -> None:
    selected = ["a.py", "b.py"]
    plan = _plan_file(tmp_path, selected)
    rc = verify_shards.main(
        [
            "--plan",
            str(plan),
            "--shard-total",
            "2",
            "--durations",
            str(tmp_path / "missing.json"),
        ]
    )
    assert rc == 1
    rc = verify_shards.main(
        [
            "--plan",
            str(plan),
            "--shard-total",
            "2",
            "--durations",
            str(tmp_path / "missing.json"),
            "--allow-stride-fallback",
        ]
    )
    assert rc == 0


# ----------------------------------------------------------------------
# generate_shard_plan.py dry-run
# ----------------------------------------------------------------------
def test_generate_shard_plan_reports_balance(tmp_path: Path, capsys) -> None:
    durations = shard_plan.load_durations(str(DURATIONS_PATH))
    items = [*sorted(durations), "tests/e2e/test_smoke_chain.py"]
    sel = tmp_path / "selected.txt"
    sel.write_text("\n".join(items) + "\n", encoding="utf-8")
    out = tmp_path / "shard-plan.json"
    rc = gsp.main(
        [
            "--selected",
            str(sel),
            "--total",
            "3",
            "--durations",
            str(DURATIONS_PATH),
            "--out",
            str(out),
        ]
    )
    assert rc == 0
    text = capsys.readouterr().out
    assert "PARTITION OK" in text
    assert "max imbalance: 0.0%" in text
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema"] == "nse-shard-plan-v1"
    assert [len(s["files"]) for s in payload["shards"]] == [104, 115, 114]
    assert payload["unmeasured_files"] == ["tests/e2e/test_smoke_chain.py"]
