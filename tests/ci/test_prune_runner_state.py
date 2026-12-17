"""Behavioral regression tests for scripts/ci/prune_runner_state.bash.

The 2026-11-10 disk-space guard ran `uv cache clean` whenever free space
fell below 5 GiB, on the premise that "the venv is intact, so the next
sync downloads only a delta". That premise is false on a cold host, and
run 47887703462 attempt 1 (2026-12-07) proved it: the wipe fired with an
EMPTY venv (lint logged "disk nearly full (3602492 KB free < 5 GB):
wiping the uv wheel cache"), the sync re-downloaded all 93 wheels
(~2.5 GB) into 3.6 GB free and died ENOSPC on triton/torch; Tests died
identically on cudnn/cublas.

The guard now NEVER wipes the cache: after pruning disposable artifacts
it fails early (exit 2) when the disk cannot hold the install — cold
venv + free < 5 GiB, warm venv + free < 1 GiB — so the lane aborts with
a clear error instead of dying mid-download.

These tests invoke the real script with stub `df`/`uv` binaries on PATH
and a fake $HOME (and fake $PRUNE_TMP_ROOT — the script's /tmp root is
overridable for tests only; production always uses /tmp), so nothing
touches the real runner state. The stubs record every `uv` invocation,
and the `cache clean` stub simulates the wipe (deletes the fake cache)
so a test asserting the markers survive would fail if the wipe ever ran.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
PRUNE_SCRIPT = REPO / "scripts" / "ci" / "prune_runner_state.bash"
ACTION = REPO / ".github" / "actions" / "setup-python-env" / "action.yml"

# The exact free-space number from run 47887703462 attempt 1 (lint).
ATTEMPT_1_FREE_KB = 3602492
COLD_FLOOR_KB = 5242880  # 5 GiB
WARM_FLOOR_KB = 1048576  # 1 GiB


def _write_stub(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _set_old(path: Path, days: int) -> None:
    """Backdate *path* (and its contents) so -mtime +N matches it."""
    old = time.time() - days * 86400
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            os.utime(os.path.join(root, name), (old, old))
    os.utime(path, (old, old))


class _Sandbox:
    """Fake HOME + stub df/uv + fake /tmp root for one script run."""

    def __init__(self, tmp_path: Path, free_kb: int) -> None:
        self.home = tmp_path / "home"
        self.tmp_root = tmp_path / "tmp"
        self.stub_bin = tmp_path / "stub-bin"
        self.uv_cache = self.home / ".cache" / "uv"
        self.venvs = self.home / ".cache" / "nse-venvs"
        self.uv_log = tmp_path / "uv-calls.log"
        for d in (self.home, self.tmp_root, self.stub_bin, self.uv_cache, self.venvs):
            d.mkdir(parents=True)
        self.uv_log.write_text("", encoding="utf-8")
        _write_stub(
            self.stub_bin / "df",
            "#!/usr/bin/env bash\nprintf 'Avail\\n%s\\n' \"${FAKE_DF_FREE_KB}\"\n",
        )
        _write_stub(
            self.stub_bin / "uv",
            "#!/usr/bin/env bash\n"
            'echo "uv $*" >> "${UV_CALL_LOG}"\n'
            'if [ "$1" = "cache" ] && [ "$2" = "clean" ]; then\n'
            '  rm -rf "${FAKE_UV_CACHE:?}"/{*,.[!.]*} 2>/dev/null || true\n'
            "fi\n"
            "exit 0\n",
        )
        # Marker files in the fake uv cache: a wipe deletes them.
        (self.uv_cache / "wheel-torch-marker").write_text("torch\n", encoding="utf-8")
        (self.uv_cache / "wheel-triton-marker").write_text("triton\n", encoding="utf-8")
        self.free_kb = free_kb

    def make_venv(self, name: str, *, warm: bool, old_days: int | None = None) -> Path:
        """Create a stable venv dir; warm = has an executable bin/python."""
        venv = self.venvs / name
        (venv / "bin").mkdir(parents=True)
        if warm:
            python = venv / "bin" / "python"
            python.write_text("#!/bin/sh\n", encoding="utf-8")
            python.chmod(0o755)
        if old_days is not None:
            _set_old(venv, old_days)
        return venv

    def env(self) -> dict:
        env = {
            "PATH": f"{self.stub_bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "PRUNE_TMP_ROOT": str(self.tmp_root),
            "FAKE_DF_FREE_KB": str(self.free_kb),
            "UV_CALL_LOG": str(self.uv_log),
            "FAKE_UV_CACHE": str(self.uv_cache),
        }
        return env

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(PRUNE_SCRIPT), *args],
            env=self.env(),
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def uv_calls(self) -> str:
        return self.uv_log.read_text(encoding="utf-8")

    def cache_markers_survive(self) -> bool:
        return (self.uv_cache / "wheel-torch-marker").exists() and (
            self.uv_cache / "wheel-triton-marker"
        ).exists()


def test_low_disk_cold_venv_never_wipes_cache_and_fails_early(tmp_path: Path) -> None:
    """(i) Low disk + cold venv: NO cache wipe — early clear error instead.

    The exact run 47887703462 attempt-1 shape: 3602492 KB free, no venv
    at the active path. The old script wiped the cache here and the sync
    then died ENOSPC re-downloading all 93 wheels; the fixed script must
    exit 2 with free + required space named, and the cache intact.
    """
    sb = _Sandbox(tmp_path, ATTEMPT_1_FREE_KB)
    active = sb.venvs / "Opselon-NexusTradingForexBot-.venv-ci-3.11"  # absent: cold
    r = sb.run(str(active))
    assert r.returncode == 2, f"cold + low disk must fail early (exit 2): {r.stdout}\n{r.stderr}"
    assert "cache clean" not in sb.uv_calls(), "script must never invoke `uv cache clean`"
    assert sb.cache_markers_survive(), "uv cache markers must survive a low-disk cold run"
    assert str(ATTEMPT_1_FREE_KB) in r.stderr, "error must name the free space"
    assert str(COLD_FLOOR_KB) in r.stderr, "error must name the required space"


def test_low_disk_warm_venv_preserves_cache_and_proceeds(tmp_path: Path) -> None:
    """(ii) Low disk + warm venv: cache preserved, sync may proceed.

    Same 3.6 GB free as attempt 1, but the venv is warm (bin/python
    exists), so the sync is a delta and 1 GiB of headroom suffices.
    The script must exit 0, run the ordinary `uv cache prune`, and
    leave the cache untouched.
    """
    sb = _Sandbox(tmp_path, ATTEMPT_1_FREE_KB)
    active = sb.make_venv("Opselon-NexusTradingForexBot-.venv-ci-3.11", warm=True)
    r = sb.run(str(active))
    assert r.returncode == 0, f"warm + low disk must proceed: {r.stdout}\n{r.stderr}"
    assert "cache prune" in sb.uv_calls(), "ordinary `uv cache prune` must still run"
    assert "cache clean" not in sb.uv_calls(), "script must never invoke `uv cache clean`"
    assert sb.cache_markers_survive(), "uv cache markers must survive a warm run"


def test_low_disk_warm_venv_below_warm_floor_fails_early(tmp_path: Path) -> None:
    """Warm venv but free space below even the 1 GiB delta floor: fail early.

    A delta can still be a large wheel (torch ~800 MB); 100 MB free
    cannot hold it. Exit 2, no wipe, cache intact.
    """
    sb = _Sandbox(tmp_path, 102400)  # 100 MB free
    active = sb.make_venv("Opselon-NexusTradingForexBot-.venv-ci-3.11", warm=True)
    r = sb.run(str(active))
    assert r.returncode == 2, f"warm + <1 GiB free must fail early (exit 2): {r.stdout}\n{r.stderr}"
    assert "cache clean" not in sb.uv_calls()
    assert sb.cache_markers_survive()


def test_high_disk_normal_prune(tmp_path: Path) -> None:
    """Healthy disk: exit 0, ordinary prune runs, cache never wiped."""
    sb = _Sandbox(tmp_path, 20 * 1024 * 1024)  # 20 GiB free
    active = sb.make_venv("Opselon-NexusTradingForexBot-.venv-ci-3.11", warm=True)
    r = sb.run(str(active))
    assert r.returncode == 0, f"healthy disk must exit 0: {r.stdout}\n{r.stderr}"
    assert "cache prune" in sb.uv_calls(), "ordinary `uv cache prune` must run"
    assert "cache clean" not in sb.uv_calls()
    assert sb.cache_markers_survive()


def test_stale_artifacts_still_pruned(tmp_path: Path) -> None:
    """(iii) Stale artifacts are still pruned; live ones are not.

    40-day-old venv for another repo, 40-day-old nse-ci cache, 2-day-old
    /tmp leftovers, and a FRESH obsolete hash-bound venv are all deleted.
    The active venv — 40 days old by mtime, because `uv pip sync`
    writes inside site-packages, not the venv top dir — survives, as
    does a fresh venv.
    """
    sb = _Sandbox(tmp_path, 20 * 1024 * 1024)
    stale_venv = sb.make_venv("other-repo-.venv-ci-3.11", warm=True, old_days=40)
    active = sb.make_venv("Opselon-NexusTradingForexBot-.venv-ci-3.11", warm=True, old_days=40)
    fresh_venv = sb.make_venv("another-repo-.venv-ci-3.11", warm=True)
    obsolete = sb.venvs / "old-repo-.venv-ci-abcdef0123456789-3.11"
    obsolete.mkdir(parents=True)  # fresh mtime: obsolete hash venvs die at ANY age
    stale_cache = sb.home / ".cache" / "nse-ci" / "mypy-cache"
    stale_cache.mkdir(parents=True)
    _set_old(stale_cache, 40)
    stale_tmp = sb.tmp_root / "tmp1234abcd"
    stale_tmp.mkdir()
    _set_old(stale_tmp, 2)
    stale_pytest = sb.tmp_root / "pytest-abc"
    stale_pytest.mkdir()
    _set_old(stale_pytest, 2)
    sessions = sb.tmp_root / "pytest-of-github-runner"
    session = sessions / "session-old"
    session.mkdir(parents=True)
    _set_old(session, 2)

    r = sb.run(str(active))
    assert r.returncode == 0, f"healthy-disk prune must exit 0: {r.stdout}\n{r.stderr}"
    assert not stale_venv.exists(), "30d+ stale venv must be pruned"
    assert not stale_cache.exists(), "30d+ stale nse-ci cache must be pruned"
    assert not stale_tmp.exists(), "24h+ /tmp tmp* dir must be pruned"
    assert not stale_pytest.exists(), "24h+ /tmp pytest-* dir must be pruned"
    assert not session.exists(), "24h+ pytest session subdir must be pruned"
    assert sessions.exists(), "pytest-of-github-runner top dir itself must stay"
    assert not obsolete.exists(), "obsolete hash-bound venv must be pruned at any age"
    assert active.exists() and (active / "bin" / "python").exists(), (
        "active venv must NEVER be age-pruned, even with a 40-day-old mtime"
    )
    assert fresh_venv.exists(), "fresh venv must survive"
    assert sb.cache_markers_survive(), "uv cache must survive the prune"


def test_active_venv_never_age_pruned_without_warmth_check(tmp_path: Path) -> None:
    """The active venv survives the 30d prune even when it has no python yet.

    A cold active venv (dir exists, bin/python missing — e.g. a crashed
    `uv venv`) is still the venv this job will create/sync into; the
    age rule must not remove the directory out from under the job.
    """
    sb = _Sandbox(tmp_path, 20 * 1024 * 1024)
    active = sb.make_venv("Opselon-NexusTradingForexBot-.venv-ci-3.11", warm=False, old_days=40)
    r = sb.run(str(active))
    assert r.returncode == 0, f"healthy-disk prune must exit 0: {r.stdout}\n{r.stderr}"
    assert active.exists(), "cold active venv dir must survive the age prune"


def test_setup_action_passes_active_venv_and_aborts_on_exit_2() -> None:
    """The setup action must pass the active venv and abort on exit 2.

    Exit 2 from the prune script is the fail-early disk guard; the
    action must turn it into a fatal ::error:: BEFORE any sync runs.
    Any other prune failure stays non-fatal (the action must not use
    a bare `|| true` that would swallow the guard).
    """
    action = ACTION.read_text(encoding="utf-8")
    assert 'prune_runner_state.bash "${VENV_DIR}"' in action, (
        "setup action must pass the active venv dir to the prune script"
    )
    assert "prune_runner_state.bash || true" not in action, (
        "setup action must not swallow the prune exit code with `|| true`"
    )
    assert "prune_rc" in action and "-eq 2" in action, (
        "setup action must distinguish exit 2 (disk guard) from other exits"
    )
    assert "::error::" in action, "setup action must report the disk guard as ::error::"
    assert "exit 1" in action, "setup action must abort the lane on the disk guard"
    # The venv path must be resolved BEFORE the prune runs, so the
    # prune knows the active venv.
    assert action.index("VENV_DIR=") < action.index("prune_runner_state.bash"), (
        "VENV_DIR must be resolved before the prune call"
    )


def test_prune_script_never_wipes_cache() -> None:
    """Static pin: `uv cache clean` must not appear anywhere in the script."""
    text = PRUNE_SCRIPT.read_text(encoding="utf-8")
    assert "cache clean" not in text
    assert "uv cache prune" in text
    assert PRUNE_SCRIPT.stat().st_mode & 0o111, "prune script must be executable"


def test_action_is_valid_yaml() -> None:
    """The edited composite action must still parse (catches YAML breakage)."""
    with open(ACTION, encoding="utf-8") as fh:
        parsed = yaml.safe_load(fh)
    steps = parsed["runs"]["steps"]
    install = [s for s in steps if s.get("id") == "install"]
    assert install, "setup action must keep the install step"
    assert "prune_runner_state.bash" in install[0]["run"]
