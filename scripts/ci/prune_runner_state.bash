#!/usr/bin/env bash
# Prune stale runner-persistent state (automatic, age-based — with one
# exception, below).
#
# A self-hosted runner accumulates state across jobs: venvs
# (~/.cache/nse-venvs), warm linter/type caches (~/.cache/nse-ci), and
# /tmp test leftovers (tmp* dirs, pytest sessions). None of it is created
# by hand — tools create it on demand — but nothing ever removed it, so a
# long-lived runner grows unbounded and a stale venv can shadow a fresh
# one. This script is the automatic counterpart: it runs at the start of
# every lane (via the setup action / OS lane) and removes only state that
# cannot belong to a live job:
#   * OBSOLETE hash-bound venv dirs (any age — see below);
#   * other venvs and nse-ci caches older than 30 days (a runner
#     executes one job at a time, and a venv in current use is touched
#     by the install step, so its mtime is fresh) — EXCEPT the active
#     venv for this job, passed as $1 (or $NSE_ACTIVE_VENV), which is
#     never deleted at any age;
#   * /tmp tmp* dirs and pytest sessions older than 24h (a concurrent
#     job's files are minutes old; the Dubai box held 107 tmp* dirs,
#     1687 model.pt files and 3.5G of pytest sessions, 2026-11-09).
# It never touches the CURRENT venv or anything younger than the
# thresholds. The uv wheel cache is managed with uv's own tool
# (`uv cache prune` below — never rm inside the cache: uv forbids
# touching it directly): prune removes unused entries and keeps what
# the current lock needs. Safe to run concurrently: every
# deletion is age-gated (except the obsolete-venv rule, which matches
# only dirs no job can reference), and failures are warnings, never
# fatal — EXCEPT the disk-space guard at the end (exit 2), which is
# deliberately fatal: see below.
#
# DISK-SPACE GUARD — FAIL EARLY, NEVER WIPE THE CACHE (2026-12-07):
# the old guard (2026-11-10) ran a full uv-cache wipe when free space
# on / fell below 5 GiB, on the premise that "the venv is intact, so the
# next sync downloads only packages missing from the venv (a delta)".
# That premise is FALSE when the venv is cold/empty — first run on a
# fresh loop, or after a venv rebuild — and wiping the cache then
# GUARANTEES the failure it was meant to prevent: run 47887703462
# attempt 1 (lint, 2026-12-07 18:14:03Z) logged "disk nearly full
# (3602492 KB free < 5 GB): wiping the uv wheel cache (venv intact,
# next sync is a delta)" with an EMPTY venv, so the sync re-downloaded
# all 93 wheels (~2.5 GB) into 3.6 GB free and died ENOSPC on
# triton/torch; Tests died identically on cudnn/cublas. The cache is
# the thing that makes a warm run fast and a cold run survivable — it
# is NEVER deleted for space. Instead, after every disposable artifact
# above has been pruned (so the measurement is post-cleanup), the guard
# checks whether the filesystem holding $HOME has room for the install
# the job is about to do, and FAILS EARLY with a clear error naming the
# free and required space instead of dying mid-download with a cryptic
# ENOSPC:
#   * cold venv (no usable venv at the active path): a full install
#     needs ~2.5 GB of downloads plus extraction headroom — 5 GiB
#     (MIN_FREE_COLD_KB) is the floor, kept from the old guard;
#   * warm venv (bin/python exists at the active path): the sync is a
#     delta, so 1 GiB (MIN_FREE_WARM_KB) of headroom suffices — enough
#     for a single large-wheel delta (largest wheel, torch, ~800 MB)
#     plus margin.
# Exit codes: 0 = pruned (or nothing to do), 2 = insufficient disk for
# the install (fail early — the caller must abort the lane BEFORE the
# sync; the setup action maps 2 to a ::error:: and exits 1). Every
# other failure is a warning, never fatal.
#
# Usage: prune_runner_state.bash [ACTIVE_VENV_DIR]
#   ACTIVE_VENV_DIR (or env NSE_ACTIVE_VENV) is the venv the calling
#   job is about to sync: it is never age-pruned, and its warmth
#   decides the guard threshold. When omitted, the guard is
#   conservative and treats the host as cold.
set -uo pipefail

# Full cold install: ~2.5 GB of downloads + extraction headroom.
MIN_FREE_COLD_KB=5242880
# Warm-venv delta sync: one large-wheel delta (~800 MB torch) + margin.
MIN_FREE_WARM_KB=1048576

ACTIVE_VENV="${1:-${NSE_ACTIVE_VENV:-}}"
# Normalize: a relative active venv is resolved against the cwd (the
# setup action passes an absolute path; a bare name is still usable).
if [ -n "${ACTIVE_VENV}" ] && [ "${ACTIVE_VENV#/}" = "${ACTIVE_VENV}" ]; then
  ACTIVE_VENV="$PWD/${ACTIVE_VENV}"
fi

prune_older_than() {
  # prune_older_than <dir> <days> <glob...>: delete matching entries
  # (files and dirs) whose mtime is older than <days> days. The active
  # venv is excluded at any age — it is the venv this job is about to
  # sync, and its top-dir mtime is NOT refreshed by `uv pip sync`
  # (sync writes inside lib/.../site-packages, not the top dir), so an
  # age rule alone cannot tell a live venv from a stale one.
  local dir="$1" days="$2"; shift 2
  [ -d "$dir" ] || return 0
  for pattern in "$@"; do
    # -mindepth 1: never delete $dir itself. -prune is unnecessary:
    # find deletes the matched dir and does not descend into it.
    # ! -path: never delete the active venv (no-op for dirs that
    # cannot contain it, e.g. /tmp).
    if [ -n "${ACTIVE_VENV}" ]; then
      find "$dir" -mindepth 1 -maxdepth 1 -name "$pattern" -mtime "+$days" ! -path "${ACTIVE_VENV}" -exec rm -rf -- {} + 2>/dev/null || true
    else
      find "$dir" -mindepth 1 -maxdepth 1 -name "$pattern" -mtime "+$days" -exec rm -rf -- {} + 2>/dev/null || true
    fi
  done
}

# OBSOLETE hash-bound venvs (2026-11-10): the setup action switched to a
# stable venv (`...-.venv-ci-<python>`) synced with `uv pip sync`, so the
# old lock-hash dirs (`...-.venv-ci-<16 hex>-<python>`, one ~6 GB dir per
# lock regen) are dead weight at ANY age — a new lock no longer mints a
# new dir, and no job references them. Delete them unconditionally: the
# 16-hex pattern cannot match the live stable venv (`...-.venv-ci-3.11`).
# CORRECTION (2026-11-10): this rule did NOT unblock Dubai — the disk
# was freed by hand (16 GB uv cache + 3.6 GB pytest temp dirs), because
# the prune never touched the uv cache and the pytest temp top dir
# stayed fresh. The obsolete-venv rule is still correct hygiene, but
# the real unblocker was the uv-cache prune below. A runner executes
# one job at a time, so nothing is using them.
if [ -d "$HOME/.cache/nse-venvs" ]; then
  find "$HOME/.cache/nse-venvs" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended -regex '.*\.venv-ci-[0-9a-f]{16}-.*' -exec rm -rf -- {} + 2>/dev/null || true
fi

# uv wheel cache (2026-11-10): the cache grew to 16 GB on Dubai and
# filled the disk — the prune never touched it before, and every
# --refresh retry re-downloaded the torch/nvidia wheels into it.
# `uv cache prune` is the supported tool (never rm inside the cache:
# uv forbids it) and removes unused entries while keeping what the
# current lock needs. Runs at the start of the setup step, when no uv
# process is running (a runner executes one job at a time), so no
# --force. Failure-proof: if uv is not on PATH yet, skip silently.
if command -v uv >/dev/null 2>&1; then
  uv cache prune 2>/dev/null || true
fi

# Other venvs (the live stable one) and warm linter/type caches older
# than 30 days. The active venv is excluded at any age (see
# prune_older_than); every other venv here is a stale per-repo venv
# whose repo has not built on this runner for a month. NOTE the glob:
# venv dirs are named `<slug>-.venv-ci-<python>`, so the pattern must
# be `*-.venv-ci-*` — the old `.venv-ci-*` never matched a real venv
# dir and the 30d venv prune was silently a no-op (found 2026-12-07
# by the regression test).
prune_older_than "$HOME/.cache/nse-venvs" 30 "*-.venv-ci-*"
prune_older_than "$HOME/.cache/nse-ci" 30 "*"

# /tmp test leftovers: tmp* dirs (pytest/tmp_path + engine clones) and
# pytest session dirs. 24h, not 30d: these are per-run artifacts, and a
# live job's files are minutes old. NOTE: /tmp/pytest-of-github-runner
# itself stays fresh (every session touches it), so its SESSION subdirs
# must be pruned by age too — the top-dir rule alone never fired, and
# the dir held 3.6 GB of stale Nov-9 sessions on Dubai (2026-11-10).
# PRUNE_TMP_ROOT is a test-only seam (tests/ci/test_prune_runner_state.py
# points it at a fake dir so the suite never touches the real /tmp);
# production always uses /tmp.
TMP_ROOT="${PRUNE_TMP_ROOT:-/tmp}"
prune_older_than "${TMP_ROOT}" 1 "tmp*"
prune_older_than "${TMP_ROOT}" 1 "pytest-*"
prune_older_than "${TMP_ROOT}" 1 ".pytest_cache*"
prune_older_than "${TMP_ROOT}/pytest-of-github-runner" 1 "*"

# Disk-space guard (2026-12-07, replaces the 2026-11-10 full-cache
# wipe — see header): after all disposable artifacts above have been
# pruned, measure the filesystem that actually holds the venv and the
# uv cache ($HOME — the runner's loop HOME, NOT necessarily /) and fail
# early if it cannot hold the install. The cache is NEVER wiped for
# space: on a cold host the wipe is what turns a tight disk into an
# ENOSPC mid-download (run 47887703462 attempt 1). Exit 2 on
# insufficient space; the setup action aborts the lane on 2 before
# any sync runs. Unmeasurable free space (df fails) is a warning, not
# a failure — a broken df must not fail a lane that might install fine.
FREE_KB="$(df -k --output=avail "${HOME}" 2>/dev/null | tail -1 | tr -dc '0-9')"
if [ -z "${FREE_KB}" ]; then
  echo "warning: could not measure free space on ${HOME} (df failed); proceeding without a disk guard" >&2
else
  if [ -n "${ACTIVE_VENV}" ] && [ -x "${ACTIVE_VENV}/bin/python" ]; then
    VENV_STATE="warm (venv present at ${ACTIVE_VENV})"
    MIN_FREE_KB="${MIN_FREE_WARM_KB}"
  else
    VENV_STATE="cold (no usable venv at ${ACTIVE_VENV:-<none>})"
    MIN_FREE_KB="${MIN_FREE_COLD_KB}"
  fi
  if [ "${FREE_KB}" -lt "${MIN_FREE_KB}" ]; then
    echo "error: not enough free disk space to install the locked environment: ${FREE_KB} KB free on ${HOME} (${VENV_STATE}), need at least ${MIN_FREE_KB} KB. The uv wheel cache was NOT wiped (wiping it on a cold host forces a full re-download and guarantees ENOSPC — run 47887703462 attempt 1). Free space on the runner (delete stale venvs/caches outside the active venv, or grow the runner disk) and re-run." >&2
    exit 2
  fi
fi

echo "runner state pruned (obsolete hash-bound venvs, uv cache prune, venvs/caches >30d except the active venv, /tmp artifacts + pytest sessions >24h; disk guard passed: ${FREE_KB:-unknown} KB free)"
