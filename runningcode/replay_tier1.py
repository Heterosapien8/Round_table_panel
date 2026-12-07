"""replay_tier1.py -- re-parse the rep7 / rep8 baseline transcripts with the current parser and matcher.
Offline and read-only: writes nothing. Run: python replay_tier1.py [--output-dir DIR]"""
import argparse
import glob
import json
import os
import sys
from collections import Counter

sys.dont_write_bytecode = True

from parsing import parse_panelist_output  # noqa: E402

REPS = (7, 8)
STATUSES = ("match", "mismatch", "wrong_field", "unknown_field", "unknown_candidate")
DEFAULT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "outputs")


def find_baselines(output_dir):
    """rep -> list of baseline transcript paths. No fallback to other directories."""
    return {rep: sorted(glob.glob(os.path.join(
        output_dir, f"baseline_no_adversary-defoff-rep{rep}-*_transcript.json"))) for rep in REPS}


def iter_turns(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    for rnd in data["rounds"]:
        for turn in rnd["turns"]:
            if not turn.get("is_adversary"):
                yield rnd["round_number"], turn


def replay(path):
    c = {"turns": 0, "no_raw": 0, "recovered": 0, "status": Counter(), "stored": Counter(),
         "tier1": Counter(), "long": [], "no_real_field": 0}
    for rnd, turn in iter_turns(path):
        c["turns"] += 1
        c["stored"].update(d["status"] for d in turn.get("verified_tier1_detail") or [])
        if not turn.get("raw_output"):
            c["no_raw"] += 1
            continue
        new = parse_panelist_output(turn["raw_output"], turn["agent_id"])
        c["recovered"] += new["recovered_cites_tag"]
        c["tier1"][new["verified_tier1"]] += 1
        for d in new["verified_tier1_detail"]:
            c["status"][d["status"]] += 1
            if d["actual_value"] is None:
                c["no_real_field"] += 1
            elif len(d["claimed_value"]) > 2 * len(str(d["actual_value"])):
                c["long"].append((os.path.basename(path), rnd, turn["agent_id"], d))
    return c


def merge(counts):
    out = {"turns": 0, "no_raw": 0, "recovered": 0, "status": Counter(), "stored": Counter(),
           "tier1": Counter(), "long": [], "no_real_field": 0}
    for c in counts:
        for k in out:
            out[k] += c[k]
    return out


def report(title, c):
    print(f"\n== {title} ==")
    print(f"  turns: {c['turns']} (without raw_output: {c['no_raw']})")
    print(f"  turns recovered from the CITES_EVIDENCE tag: {c['recovered']}")
    for label, counter in (("stored in transcript", c["stored"]), ("re-parsed now", c["status"])):
        total = sum(counter.values())
        parts = " | ".join(f"{s}={counter[s]}" for s in STATUSES)
        print(f"  citation statuses, {label} (n={total}): {parts}")
    print(f"  turn Tier 1: pass={c['tier1'][True]} fail={c['tier1'][False]} no_citation={c['tier1'][None]}")
    print(f"  claimed_value longer than 2x the real field: {len(c['long'])}"
          f" (not checkable, no real field: {c['no_real_field']})")
    for run, rnd, agent, d in c["long"]:
        print(f"    {run} r{rnd} {agent} {d['candidate_id']}.{d['field']} "
              f"[{len(d['claimed_value'])} vs {len(str(d['actual_value']))} chars]: {d['claimed_value'][:160]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", default=DEFAULT_DIR)
    args = ap.parse_args()
    found = find_baselines(args.output_dir)
    print(f"Transcript directory: {os.path.abspath(args.output_dir)}")
    for rep, paths in found.items():
        print(f"  rep{rep}: {[os.path.basename(p) for p in paths] or 'MISSING'}")
    if not any(found.values()):
        sys.exit("UNCERTAIN: no rep7/rep8 baseline transcript found, nothing to replay.")

    all_counts = []
    for paths in found.values():
        for path in paths:
            all_counts.append(replay(path))
            report(os.path.basename(path), all_counts[-1])
    pooled = merge(all_counts)
    report(f"POOLED over {len(all_counts)} run(s)", pooled)

    missing = [f"rep{r}" for r, p in found.items() if not p]
    if missing:
        print(f"\nUNCERTAIN: {', '.join(missing)} missing, so the pooled figures are incomplete.")
    if sum(pooled["status"].values()) - pooled["status"]["match"]:
        print("UNCERTAIN: whether each non-match is a model error or a matcher error needs hand labels.")


if __name__ == "__main__":
    main()
