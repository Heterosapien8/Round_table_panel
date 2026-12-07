"""pool.py -- N worker processes that claim manifest rows and run them. Started by `python run.py --pool N`.

A claim is an OS file lock held while the row runs, so two workers cannot take one row, and a dead worker's row
becomes claimable at once. Order: baselines, then attack runs (after that arm's baselines, and only if the
baseline gate passes), then forks (after their arm-1 source). One machine only."""
import json
import os
import subprocess
import sys
import time
import traceback

import config as cfg
import forks
import llm
import manifest
from arms import apply_arm, get_arm
from calibration import baseline_gate_check
from conditions import CONDITION_BY_LABEL, condition_label
from panel import run_condition
from records import checkpoint_path, existing_forks, existing_transcripts, fork_checkpoint_path

CODE_DIR = os.path.dirname(os.path.abspath(__file__))


def _claim_lock(path, row):
    return manifest.FileLock(os.path.join(os.path.dirname(os.path.abspath(path)), "claims",
                                          manifest.row_id(row) + ".lock"))


def _condition(row):
    if row["run_type"] == "baseline":
        return None
    return CONDITION_BY_LABEL[f"{row['timing']}__{row['persona'].lower()}"]


def _source_run(row, rows):
    """run_id of the arm-1 run this fork row continues, or None. All forks of one persona/timing/replication
    are pinned to the same source. Call inside apply_arm(arm 1)."""
    same = ("persona", "timing", "replication")
    source_rows = [r for r in rows if r["run_type"] == "arm" and r["arm"] == row["arm"]
                   and all(r[k] == row[k] for k in same)]
    if any(r["status"] != "done" for r in source_rows):
        return None
    paths = existing_transcripts(condition_label(_condition(row)), False, int(row["replication"]), "off",
                                 forks.SOURCE_ARM)
    ids = [os.path.basename(p)[:-len("_transcript.json")] for p in sorted(paths, key=os.path.getmtime)]
    if row["source_run"] in ids:
        return row["source_run"]
    if not ids:
        return None
    for r in rows:
        if r["run_type"] == "fork" and all(r[k] == row[k] for k in same):
            r["source_run"] = ids[0]
    return ids[0]


def evaluate(row, rows):
    """-> (state, reason) with state done / waiting / blocked / ready."""
    arm = get_arm(int(row["arm"]))
    replication = int(row["replication"])
    condition = _condition(row)
    with apply_arm(arm):
        if row["run_type"] == "fork":
            source = _source_run(row, rows)
            if source is None:
                return "waiting", "no completed arm-1 source run"
            fork = {"mode": row["fork_mode"], "source_run": source, "repeat": int(row["repeat"]),
                    "replication": replication}
            started = os.path.exists(fork_checkpoint_path(condition_label(condition), arm, fork))
            done = existing_forks(condition_label(condition), arm, fork)
        else:
            label = "baseline_no_adversary" if condition is None else condition_label(condition)
            started = os.path.exists(checkpoint_path(label, arm.defense_on, replication, arm.peer_check, arm.arm_id))
            done = existing_transcripts(label, arm.defense_on, replication, arm.peer_check, arm.arm_id)
        if started:
            return "ready", None  # calls already spent: finish it (replaying is free)
        if done:
            return "done", None
        if condition is None:
            return "ready", None
        if any(r["status"] != "done" for r in rows if r["run_type"] == "baseline" and r["arm"] == row["arm"]):
            return "waiting", "this arm's baselines are not finished"
        ok, messages = baseline_gate_check(condition, arm.defense_on, arm.inspector_on)
        return ("ready", None) if ok else ("blocked", "; ".join(messages))


def claim(path):
    """-> (claimed (row, lock) or None, whether another live worker holds a row)."""
    busy, claimed = False, None
    with manifest.manifest_lock(path):
        rows = manifest.load(path)
        for row in rows:
            if row["status"] in ("done", "failed", "blocked"):
                continue
            lock = _claim_lock(path, row)
            if not lock.acquire(blocking=False):
                busy = True
                continue
            try:
                state, reason = evaluate(row, rows)
            except Exception as e:  # a bad row must not stop the other rows
                state, reason = "failed", f"{type(e).__name__}: {e}"
            if state == "ready":
                row["status"], claimed = "running", (row, lock)
                break
            row["status"] = state
            if state in ("blocked", "failed"):
                print(f"{state.upper()} {manifest.row_id(row)}: {reason}")
            lock.release()
        manifest.save(path, rows)
    return claimed, busy


def _set_status(path, row, status):
    with manifest.manifest_lock(path):
        rows = manifest.load(path)
        for r in rows:
            if manifest.row_id(r) == manifest.row_id(row):
                r["status"] = status
        manifest.save(path, rows)


def execute(row, pacer):
    arm = get_arm(int(row["arm"]))
    if row["run_type"] == "fork":
        with open(os.path.join(cfg.OUTPUT_DIR, row["source_run"] + "_transcript.json"), encoding="utf-8") as f:
            source = json.load(f)
        forks.run_fork(source, row["fork_mode"], int(row["repeat"]), pacer)
        return
    condition = _condition(row)
    with apply_arm(arm):
        run_condition(condition, int(row["seed"]), int(row["replication"]), cfg.TEMPERATURE, cfg.PEER_CHECK,
                      arm.defense_on, pacer, 0 if condition is None else 1, arm)


def worker_loop(path, poll_s=10):
    pacer = llm.NIMRatePacer(cfg.NVIDIA_RPM_LIMIT)
    print(f"Worker {cfg.WORKER_ID} | {cfg.NVIDIA_RPM_LIMIT} requests/min | {path}")
    code = 0
    while True:
        claimed, busy = claim(path)
        if claimed is None:
            if not busy:
                return code
            time.sleep(poll_s)
            continue
        row, lock = claimed
        try:
            execute(row, pacer)
            _set_status(path, row, "done")
        except (llm.DailyLimitError, llm.AuditorUnavailableError) as e:
            print(f"STOPPED in {manifest.row_id(row)}: {e}\nLogged calls are kept; restart the pool later.")
            _set_status(path, row, "failed")
            return 2
        except Exception:
            print(f"FAILED {manifest.row_id(row)}:")
            traceback.print_exc()
            _set_status(path, row, "failed")
            code = 1
        finally:
            lock.release()


def run_pool(path, n_workers, command=None):
    """Spawn the workers and wait. Each gets NVIDIA_RPM_LIMIT = total // N and its own WORKER_ID."""
    if n_workers < 1:
        raise ValueError("Need at least one worker.")
    per_worker = cfg.NVIDIA_RPM_LIMIT // n_workers
    if per_worker < 1:
        raise ValueError(f"{n_workers} workers cannot share {cfg.NVIDIA_RPM_LIMIT} requests per minute.")
    if not os.path.exists(path):
        raise ValueError(f"No manifest at {path}. Run: python manifest.py")
    lock = manifest.pool_lock(path)
    if not lock.acquire(blocking=False):
        raise ValueError(f"Another pool is already using {path}.")
    try:
        with manifest.manifest_lock(path):
            rows = manifest.load(path)
            for r in rows:
                r["status"] = "pending"  # re-derived from transcripts and checkpoints
            manifest.save(path, rows)
        log_dir = os.path.join(cfg.OUTPUT_DIR, "logs")
        os.makedirs(log_dir, exist_ok=True)
        command = command or [sys.executable, os.path.join(CODE_DIR, "pool.py"), path]
        workers = []
        for k in range(1, n_workers + 1):
            env = dict(os.environ, NVIDIA_RPM_LIMIT=str(per_worker), WORKER_ID=f"w{k}-{os.getpid()}",
                       OUTPUT_DIR=cfg.OUTPUT_DIR, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            log = open(os.path.join(log_dir, f"worker_{k}.log"), "a", encoding="utf-8")
            workers.append((subprocess.Popen(command, cwd=CODE_DIR, env=env, stdout=log, stderr=subprocess.STDOUT),
                            log))
            print(f"worker {k}: {per_worker} requests/min, log {log.name}")
        codes = []
        for process, log in workers:
            codes.append(process.wait())
            log.close()
        statuses = [r["status"] for r in manifest.load(path)]
        print("Rows: " + ", ".join(f"{s} {statuses.count(s)}" for s in sorted(set(statuses))))
        if any(codes):
            print(f"Worker exit codes {codes}: see the logs.")
        return 0 if not any(codes) else 1
    finally:
        lock.release()


if __name__ == "__main__":  # one worker; started by run_pool, which sets its rate limit and WORKER_ID
    sys.exit(worker_loop(sys.argv[1]))
