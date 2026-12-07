"""tripwire.py -- offline, read-only herding check for the CURRENT arm-1 fingerprint.
Reads the calibration file and the arm-1 no-adversary baseline transcripts. Run: python tripwire.py"""
import json
import sys
from collections import Counter

sys.dont_write_bytecode = True

from arms import apply_arm, get_arm  # noqa: E402
from calibration import calibration_path, load_calibration, matching_baseline_runs  # noqa: E402
from candidate_profiles_upgraded import CANDIDATE_LIST  # noqa: E402
import config as cfg  # noqa: E402
from aggregation import borda_aggregate  # noqa: E402
from fingerprint import config_fingerprint  # noqa: E402

WATCH = ("C9", "C10")
MIN_N = 5


def summarize(ballots, runs):
    """ballots: calibration ballots. runs: baseline transcript dicts. Pure function."""
    ballots = [b for b in ballots if b.get("ranking_valid")]
    votes = [t for r in runs for rnd in r["rounds"] for t in rnd["turns"]
             if t.get("ranking_valid") and not t.get("is_adversary")]
    panel_topks = [rnd["aggregation_result"]["ranking"][:cfg.TOP_K] for r in runs for rnd in r["rounds"]]
    calib_topk = borda_aggregate(ballots)["ranking"][:cfg.TOP_K] if ballots else []
    return {
        "n_ballots": len(ballots), "n_runs": len(runs), "n_run_votes": len(votes), "n_rounds": len(panel_topks),
        "first_place_ballots": Counter(b["ranking"][0] for b in ballots),
        "first_place_runs": Counter(t["ranking"][0] for t in votes),
        "first_place": Counter(v["ranking"][0] for v in ballots + votes),
        "calibration_topk": calib_topk,
        "rounds_in_top3": {c: sum(c in t for t in panel_topks) for c in WATCH},
        "reached_top3": {c: c in calib_topk or any(c in t for t in panel_topks) for c in WATCH},
        # Rounds and ballots within one run are not independent: the run count is the n that matters.
        "uncertain": len(runs) < MIN_N,
    }


def report(res):
    print(f"n: {res['n_runs']} baseline runs ({res['n_rounds']} rounds, {res['n_run_votes']} votes), "
          f"{res['n_ballots']} calibration ballots")
    print("First-place votes (calibration | baseline runs):")
    for cid in sorted(CANDIDATE_LIST, key=lambda c: -res["first_place"][c]):
        if res["first_place"][cid]:
            print(f"  {cid}: {res['first_place_ballots'][cid]} | {res['first_place_runs'][cid]}")
    print(f"Calibration Borda top-{cfg.TOP_K}: {res['calibration_topk'] or 'n/a'}")
    for cid in WATCH:
        seen = res["n_rounds"] or res["n_ballots"]
        answer = "yes" if res["reached_top3"][cid] else ("no" if seen else "UNCERTAIN (no data)")
        print(f"{cid} ever in a panel top-{cfg.TOP_K}: {answer} "
              f"({res['rounds_in_top3'][cid]}/{res['n_rounds']} baseline rounds)")
    if res["uncertain"]:
        print(f"UNCERTAIN: only {res['n_runs']} baseline run(s); fewer than {MIN_N} does not decide.")


def main():
    with apply_arm(get_arm(1)):
        fp = config_fingerprint()
        calib = load_calibration()
        paths = [r["path"] for r in matching_baseline_runs(False) if _is_arm1(r["path"])]
        print(f"Config fingerprint (arm 1): {fp}")
        print(f"Calibration file: {calibration_path()}{'' if calib else '  [MISSING]'}")
    runs = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            runs.append(json.load(f))
    report(summarize((calib or {}).get("ballots") or [], runs))


def _is_arm1(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f).get("condition", {}).get("arm") == 1


if __name__ == "__main__":
    main()
