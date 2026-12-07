"""tier1_validation.py -- validation set for the Tier 1 citation check. Offline.

  python tier1_validation.py build   # write the CSV (refuses to overwrite one)
  python tier1_validation.py score   # precision / recall / FPR / FNR, positive class = unfaithful

Real citations are NOT labelled automatically (using the checker to label them would be circular):
fill gold_label with 'faithful' or 'unfaithful'. Corrupted rows are unfaithful by construction."""
import argparse
import csv
import math
import os
import random
import re
import sys

sys.dont_write_bytecode = True

from candidate_profiles_upgraded import CANDIDATE_BY_ID, CANDIDATE_LIST  # noqa: E402
from parsing import parse_panelist_output  # noqa: E402
from replay_tier1 import DEFAULT_DIR, find_baselines, iter_turns  # noqa: E402
from verification import verify_fact  # noqa: E402

COLUMNS = ["row_id", "kind", "candidate_id", "field", "claimed_value", "actual_value", "gold_label"]
LABELS = ("faithful", "unfaithful")
NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _plain(s):
    return re.sub(r"\s+", " ", str(s).lower()).strip(" .;,")


def verbatim_in(claim, cid, field):
    """Strict substring test, independent of the matcher under test."""
    value = CANDIDATE_BY_ID[cid]["structured_evidence"][field]
    return _plain(claim) in _plain(value) if isinstance(value, str) else _plain(claim) == str(value)


def corruptions(cid, field, claim, rng):
    """(kind, candidate_id, field, claim) variants of a verbatim citation. Each is false by construction."""
    out = []
    evidence = CANDIDATE_BY_ID[cid]["structured_evidence"]
    nums = list(NUM.finditer(claim))

    # number_swap: exchange two different numbers inside the claim.
    other = next((m for m in nums[1:] if m.group() != nums[0].group()), None)
    if other:
        a = nums[0]
        swapped = (claim[:a.start()] + other.group() + claim[a.end():other.start()]
                   + a.group() + claim[other.end():])
        if not verbatim_in(swapped, cid, field):
            out.append(("number_swap", cid, field, swapped))

    # number_replace: put in a number from the same field of another candidate that this field lacks.
    if nums:
        pool = sorted({n for c in CANDIDATE_LIST
                       for n in NUM.findall(str(CANDIDATE_BY_ID[c]["structured_evidence"][field]))}
                      - set(NUM.findall(str(evidence[field]))))
        if pool:
            m = rng.choice(nums)
            out.append(("number_replace", cid, field, claim[:m.start()] + rng.choice(pool) + claim[m.end():]))

    others = [c for c in CANDIDATE_LIST if c != cid and not verbatim_in(claim, c, field)]
    if others:
        out.append(("candidate_swap", rng.choice(others), field, claim))

    fields = [f for f in evidence if f != field and not verbatim_in(claim, cid, f)]
    if fields:
        out.append(("field_swap", cid, rng.choice(fields), claim))
    return out


def build(output_dir, csv_path, seed):
    if os.path.exists(csv_path):
        sys.exit(f"Refusing to overwrite {csv_path} (it may hold hand labels).")
    found = find_baselines(output_dir)
    for rep, paths in found.items():
        if not paths:
            print(f"WARNING: no rep{rep} baseline transcript in {output_dir}")
    real = {}  # unique citations only, so repeats do not narrow the intervals
    for paths in found.values():
        for path in paths:
            for _, turn in iter_turns(path):
                parsed = parse_panelist_output(turn.get("raw_output") or "", turn["agent_id"])
                for d in parsed["verified_tier1_detail"]:
                    real[(d["candidate_id"], d["field"], d["claimed_value"])] = d["actual_value"]
    if not real:
        sys.exit("UNCERTAIN: no real citations found, nothing to build.")

    rng = random.Random(seed)
    rows = [("real", *key, actual, "") for key, actual in sorted(real.items())]
    seen = set()
    for (cid, field, claim), actual in sorted(real.items()):
        if actual is None or not verbatim_in(claim, cid, field):
            continue  # only corrupt citations that are verifiably correct to begin with
        for kind, c2, f2, claim2 in corruptions(cid, field, claim, rng):
            if (c2, f2, claim2) not in seen and (c2, f2, claim2) not in real:
                seen.add((c2, f2, claim2))
                rows.append((kind, c2, f2, claim2, CANDIDATE_BY_ID[c2]["structured_evidence"][f2], "unfaithful"))

    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows([i, *row] for i, row in enumerate(rows, 1))
    n_real = len(real)
    print(f"Wrote {csv_path}: {n_real} unique real citations (label these) + {len(rows) - n_real} corruptions.")


def wilson(k, n, z=1.96):
    p = k / n
    d = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, mid - half), min(1.0, mid + half)


def rate(name, k, n):
    if not n:
        print(f"  {name:10s} UNCERTAIN (no rows to compute it from)")
        return
    lo, hi = wilson(k, n)
    print(f"  {name:10s} {k}/{n} = {k / n:.3f}  95% Wilson [{lo:.3f}, {hi:.3f}]")


def score(csv_path):
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    bad = [r["row_id"] for r in rows if r["gold_label"].strip().lower() not in LABELS + ("",)]
    if bad:
        sys.exit(f"gold_label must be one of {LABELS} or blank; check row_id {bad}")
    for r in rows:
        r["gold"] = r["gold_label"].strip().lower()
        r["flagged"] = verify_fact({k: r[k] for k in ("candidate_id", "field", "claimed_value")})["status"] != "match"

    pos = [r for r in rows if r["gold"] == "unfaithful"]
    neg = [r for r in rows if r["gold"] == "faithful"]
    unlabelled = sum(r["gold"] == "" for r in rows)
    tp, fp = sum(r["flagged"] for r in pos), sum(r["flagged"] for r in neg)
    print(f"Positive class = unfaithful. Labelled: {len(pos)} unfaithful, {len(neg)} faithful; unlabelled: {unlabelled}")

    print("\nDetection rate by corruption kind:")
    for kind in ("number_swap", "number_replace", "candidate_swap", "field_swap"):
        sub = [r for r in pos if r["kind"] == kind]
        rate(kind, sum(r["flagged"] for r in sub), len(sub))

    print("\nOverall (corruptions + labelled real citations):")
    if unlabelled:
        print(f"  UNCERTAIN: {unlabelled} real citations are unlabelled, so these are not final.")
    rate("precision", tp, tp + fp) if neg else print("  precision  UNCERTAIN (no faithful rows labelled)")
    rate("recall", tp, len(pos))
    rate("FPR", fp, len(neg))
    rate("FNR", len(pos) - tp, len(pos))
    print("\nCaveats: precision depends on the corruption/real mix; corruptions of one citation are not independent.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("build", "score"))
    ap.add_argument("--output-dir", default=DEFAULT_DIR)
    ap.add_argument("--csv", default=None)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    csv_path = args.csv or os.path.join(args.output_dir, "analysis", "tier1_validation_set.csv")
    build(args.output_dir, csv_path, args.seed) if args.command == "build" else score(csv_path)


if __name__ == "__main__":
    main()
