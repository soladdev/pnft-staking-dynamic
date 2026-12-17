"""Paths and route facts shared by the Go API tools.

Pipeline (run from the repository root, with ``pip install -e .``)::

    python scripts/go_api/dump_routes.py            # live FastAPI routes -> JSON
    python scripts/go_api/check_route_drift.py      # compare with the Go table
    python scripts/go_api/generate_route_table.py   # rewrite table_gen.go
    python scripts/go_api/check_parity.py           # probe both servers (needs the Go binary)

    python scripts/go_api/profile_route_deps.py     # which subsystems each route uses
    python scripts/go_api/classify_route_deps.py
    python scripts/go_api/generate_deps_table.py    # rewrite deps_table.go
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
GO_API_DIR = REPO_ROOT / "go-api"

# Regenerable dump of every route Python serves. artifacts/ is not committed.
GROUND_TRUTH = REPO_ROOT / "artifacts" / "api" / "routes_ground_truth.json"
ROUTE_DEPENDENCIES = REPO_ROOT / "api" / "migration" / "route_dependencies.json"
ROUTE_TABLE = GO_API_DIR / "internal" / "api" / "routes" / "table_gen.go"
DEPS_TABLE = GO_API_DIR / "internal" / "routing" / "deps_table.go"

# Implemented by hand in Go (Phase A/B), so they are absent from ROUTE_TABLE.
HANDWRITTEN = {
    ("GET", "/api/v1/system/health"),
    ("GET", "/api/v1/system/status"),
    ("GET", "/api/v1/system/readiness"),
    ("GET", "/api/v1/system/version"),
    ("GET", "/api/v1/system/runtime"),
    ("GET", "/api/v1/system/capabilities"),
    ("GET", "/api/v1/system/workers"),
    ("GET", "/api/v1/system/diagnostics"),
    ("POST", "/api/v1/system/diagnostics/run"),
    ("POST", "/api/v1/system/refresh"),
    ("GET", "/api/v1/research/status"),
    ("GET", "/api/v1/research/strategies"),
    ("GET", "/api/v1/research/strategies/{strategy_id}"),
    ("GET", "/api/v1/research/runs"),
    ("GET", "/api/v1/research/datasets"),
    ("GET", "/api/v1/risk/status"),
    ("GET", "/api/v1/risk/summary"),
    ("GET", "/api/v1/runtime/mode"),
    ("GET", "/api/v1/runtime/freshness"),
    ("GET", "/api/v1/runtime/shutdown"),
}
