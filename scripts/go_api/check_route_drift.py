"""Diff the regenerated route table against the committed table_gen.go.

Reports routes Python serves that Go does NOT (drift = future 404s) and routes
Go registers that Python no longer serves (dead surface). Exits 1 on either.
"""

from __future__ import annotations

import json
import re
import sys

from common import GROUND_TRUTH, HANDWRITTEN
from common import ROUTE_TABLE as TABLE


def main() -> int:
    recs = json.loads(GROUND_TRUTH.read_text(encoding="utf-8"))
    py = {(r["method"], r["path"]) for r in recs if r["method"] not in ("HEAD", "OPTIONS", "MOUNT")}

    src = TABLE.read_text(encoding="utf-8")
    go = {tuple(m) for m in re.findall(r'\{Method: "([A-Z]+)", Path: "([^"]+)"', src)}

    missing = sorted(py - go - HANDWRITTEN)
    dead = sorted(go - py)
    print(f"python operations: {len(py)}")
    print(f"go table entries  : {len(go)} (+{len(HANDWRITTEN)} handwritten)")
    print(f"\n=== DRIFT: python serves, go does not: {len(missing)} ===")
    for m, p in missing:
        print(f"   {m:6s} {p}")
    print(f"\n=== DEAD: go registers, python no longer serves: {len(dead)} ===")
    for m, p in dead:
        print(f"   {m:6s} {p}")
    return 1 if missing or dead else 0


if __name__ == "__main__":
    sys.exit(main())
