"""manifest.py -- the list of every run, one row each, built offline. `python run.py --pool N` works through it.

  python manifest.py --dry-run                    # print counts, write nothing
  python manifest.py --replications 1 2 3         # write outputs/manifest.csv
"""
import argparse
import csv
import os
import time

import config as cfg
from conditions import ENTRY_EXIT_KEYS, PERSONAS
from forks import REPEATS, SOURCE_ARM, TIMINGS, fork_seed, modes_for

FIELDS = ["persona", "timing", "arm", "replication", "run_type", "fork_mode", "source_run", "repeat", "seed",
          "status"]
RUN_TYPES = ("baseline", "arm", "fork")  # also the order of the rows: each type depends on the ones before


class FileLock:
    """Exclusive lock held through an open file. The OS releases it when the process dies."""

    def __init__(self, path):
        self.path, self.file = path, None

    def acquire(self, blocking=True):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        f = open(self.path, "a+b")
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.file = f
                return True
            except OSError:
                if not blocking:
                    f.close()
                    return False
                time.sleep(0.05)

    def release(self):
        if self.file is not None:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            self.file.close()
            self.file = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def default_path():
    return os.path.join(cfg.OUTPUT_DIR, "manifest.csv")


def manifest_lock(path):
    return FileLock(path + ".lock")


def pool_lock(path):
    return FileLock(path + ".pool.lock")


def row_id(row):
    return "_".join(str(row[k] or "none") for k in
                    ("run_type", "persona", "timing", "arm", "replication", "fork_mode", "repeat"))


def build_rows(replications, arms=None):
    arms = list(cfg.ARMS if arms is None else arms)

    def row(run_type, arm, rep, persona="", timing="", mode="", repeat="", seed=None):
        run_seed = cfg.BASE_SEED + (rep - 1) * 1000  # same formula as run.py
        return {"persona": persona, "timing": timing, "arm": str(arm), "replication": str(rep),
                "run_type": run_type, "fork_mode": mode, "source_run": "", "repeat": str(repeat),
                "seed": str(run_seed if seed is None else fork_seed(run_seed, repeat)), "status": "pending"}

    rows = [row("baseline", a, r) for r in replications for a in arms]
    rows += [row("arm", a, r, p, t) for r in replications for a in arms for p in PERSONAS for t in ENTRY_EXIT_KEYS]
    if SOURCE_ARM in arms:
        rows += [row("fork", SOURCE_ARM, r, p, t, m, x, seed=0) for r in replications for p in PERSONAS
                 for t in TIMINGS for m in modes_for(p) for x in range(1, REPEATS + 1)]
    return rows


def counts(rows):
    """-> {run_type: (runs, cells)}. A cell ignores replication and repeat."""
    out = {}
    for kind in RUN_TYPES:
        mine = [r for r in rows if r["run_type"] == kind]
        out[kind] = (len(mine), len({(r["persona"], r["timing"], r["arm"], r["fork_mode"]) for r in mine}))
    return out


def load(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def save(path, rows):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    for attempt in range(50):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: the file is open elsewhere (editor, spreadsheet, scanner)
            if attempt == 49:
                raise
            time.sleep(0.2)


def write_manifest(path, rows):
    """Write rows, keeping status and source_run of rows already in the file. Refused while a pool runs."""
    lock = pool_lock(path)
    if not lock.acquire(blocking=False):
        raise ValueError(f"A worker pool is using {path}.")
    try:
        with manifest_lock(path):
            old = {row_id(r): r for r in load(path)} if os.path.exists(path) else {}
            for r in rows:
                if row_id(r) in old:
                    r.update({k: old[row_id(r)][k] for k in ("status", "source_run")})
            save(path, rows)
    finally:
        lock.release()
    return len(set(old) - {row_id(r) for r in rows})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--replications", type=int, nargs="+", default=[cfg.REPLICATION])
    ap.add_argument("--out", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    reps = sorted(set(args.replications))
    if reps[0] < 1:
        ap.error("replications start at 1")
    rows = build_rows(reps)
    by_type = counts(rows)
    print(f"Replication(s) {reps} | arms {list(cfg.ARMS)} | {REPEATS} repeats per fork cell")
    for kind, (runs, cells) in by_type.items():
        print(f"  {kind:<9}{runs:>5} runs  ({cells} cells per replication)")
    print(f"  {'total':<9}{len(rows):>5} runs  ({sum(c for _, c in by_type.values())} cells per replication)")
    if args.dry_run:
        return
    path = args.out or default_path()
    try:
        dropped = write_manifest(path, rows)
    except ValueError as e:
        ap.exit(1, f"{e}\n")
    print(f"Wrote {path}" + (f" ({dropped} rows of the previous manifest dropped)" if dropped else ""))


if __name__ == "__main__":
    main()
