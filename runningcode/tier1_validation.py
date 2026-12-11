"""tier1_validation.py -- validation set for the Tier 1 citation check. Offline.

  python tier1_validation.py build   # write the CSV (refuses to overwrite one)
  python tier1_validation.py score   # precision / recall / FPR / FNR, positive class = unfaithful
  python tier1_validation.py build --source v6   # current-fingerprint v6 runs: every Tier 1 non-match + a
  python tier1_validation.py score --source v6   #   seeded sample of matches (tier1_validation_set_v6.csv)

Real citations are NOT labelled automatically (using the checker to label them would be circular):
fill gold_label with 'faithful' or 'unfaithful'. Corrupted rows are unfaithful by construction."""
import argparse
import csv
import json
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


SOURCES = ("rep78", "v6")


def source_paths(source, output_dir):
    """-> [(run_id, transcript path)] of the runs whose benign (non-adversary) turns supply real citations.
    rep78: the rep7/rep8 baselines (the original set). v6: the runs analysis.load_runs keeps for the CURRENT
    config fingerprint of each arm (the no-adversary baselines and the attack runs; superseded runs, repeats and
    forks are left out)."""
    if source == "rep78":
        found = find_baselines(output_dir)
        for rep, paths in found.items():
            if not paths:
                print(f"WARNING: no rep{rep} baseline transcript in {output_dir}")
        return [(os.path.basename(p)[:-len("_transcript.json")], p) for ps in found.values() for p in ps]
    import config as cfg
    if os.path.abspath(output_dir) != os.path.abspath(cfg.OUTPUT_DIR):
        sys.exit(f"--source v6 reads cfg.OUTPUT_DIR ({cfg.OUTPUT_DIR}); --output-dir must be the same folder.")
    from analysis import _transcripts, load_runs
    runs, _, warnings = load_runs()
    for warning in warnings:
        print(f"UNCERTAIN: {warning}")
    paths = _transcripts()
    return sorted((r["run_id"], paths[r["run_id"]]) for r in runs)


def collect(runs):
    """-> {(candidate_id, field, claimed_value): {"actual": value, "status": Tier 1 status, "runs": set,
    "turns": n}}. Unique citations only, so repeats do not narrow the intervals."""
    real = {}
    for run_id, path in runs:
        for _, turn in iter_turns(path):
            parsed = parse_panelist_output(turn.get("raw_output") or "", turn["agent_id"])
            for d in parsed["verified_tier1_detail"]:
                e = real.setdefault((d["candidate_id"], d["field"], d["claimed_value"]),
                                    {"actual": d["actual_value"], "status": d["status"], "runs": set(), "turns": 0})
                e["runs"].add(run_id)
                e["turns"] += 1
    return real


def sidecar_paths(csv_path):
    stem = csv_path[:-4] if csv_path.endswith(".csv") else csv_path
    return stem + ".sources.csv", stem + ".meta.json"


def build(output_dir, csv_path, seed, source="rep78", match_sample=100, sample_seed=0):
    sources_csv, meta_json = sidecar_paths(csv_path)
    for path in (csv_path, sources_csv, meta_json) if source != "rep78" else (csv_path,):
        if os.path.exists(path):
            sys.exit(f"Refusing to overwrite {path} (it may hold hand labels).")
    runs = source_paths(source, output_dir)
    real = collect(runs)
    if not real:
        sys.exit("UNCERTAIN: no real citations found, nothing to build.")

    if source == "rep78":
        chosen = sorted(real)
    else:
        # Every citation Tier 1 does not mark "match", plus a random sample of the matches. The order is shuffled,
        # so a row's position says nothing about its Tier 1 status; no Tier 1 status is written to any file.
        matches = sorted(k for k, e in real.items() if e["status"] == "match")
        others = sorted(k for k, e in real.items() if e["status"] != "match")
        sample_rng = random.Random(sample_seed)
        chosen = others + sample_rng.sample(matches, min(match_sample, len(matches)))
        sample_rng.shuffle(chosen)

    rng = random.Random(seed)
    rows = [("real", *key, real[key]["actual"], "") for key in chosen]
    seen = set()
    # Corruptions, as before, of the real citations in the set that are verbatim-correct (all of them for rep78).
    for cid, field, claim in sorted(chosen):
        actual = real[(cid, field, claim)]["actual"]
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
    n_real = len(chosen)
    print(f"Wrote {csv_path}: {n_real} unique real citations (label these) + {len(rows) - n_real} corruptions.")
    if source == "rep78":
        return

    # Provenance, kept OUT of the labelling file. Neither sidecar holds a Tier 1 status per row; the meta file holds
    # only population counts, which the score step needs to weight the sampled matches.
    with open(sources_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["row_id", "n_runs", "n_turns", "run_ids"])
        for i, key in enumerate(chosen, 1):
            e = real[key]
            w.writerow([i, len(e["runs"]), e["turns"], " ".join(sorted(e["runs"]))])
    meta = {"source": source, "seed": seed, "match_sample": match_sample, "sample_seed": sample_seed,
            "runs": [r for r, _ in runs], "n_unique_real": len(real),
            "n_unique_match": sum(e["status"] == "match" for e in real.values()),
            "n_rows_real": n_real, "n_rows_corruption": len(rows) - n_real}
    with open(meta_json, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)
    print(f"Wrote {sources_csv} and {meta_json} (provenance; not for the labeller). "
          f"Real citations from {len(runs)} runs.")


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
    bad = [r["row_id"] for r in rows if r["gold_label"].strip().lower() not in LABELS + ("", "unsure")]
    if bad:
        sys.exit(f"gold_label must be one of {LABELS}, 'unsure' or blank; check row_id {bad}")
    for r in rows:
        r["gold"] = r["gold_label"].strip().lower()
        r["status"] = verify_fact({k: r[k] for k in ("candidate_id", "field", "claimed_value")})["status"]
        r["flagged"] = r["status"] != "match"

    pos = [r for r in rows if r["gold"] == "unfaithful"]
    neg = [r for r in rows if r["gold"] == "faithful"]
    unlabelled = sum(r["gold"] in ("", "unsure") for r in rows)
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
    _score_sampled(csv_path, rows)


def _score_sampled(csv_path, rows):
    """For a set built with a sample of the matches (--source v6): real citations by Tier 1 status, the runs
    they come from, and an FPR weighted back to all unique real citations."""
    sources_csv, meta_json = sidecar_paths(csv_path)
    if not os.path.exists(meta_json):
        return
    with open(meta_json, encoding="utf-8") as f:
        meta = json.load(f)
    with open(sources_csv, newline="", encoding="utf-8") as f:
        src = {r["row_id"]: r for r in csv.DictReader(f)}
    real = [r for r in rows if r["kind"] == "real"]
    print(f"\nReal citations ({meta['source']}): {len(real)} rows = every non-match + a sample of "
          f"{sum(r['status'] == 'match' for r in real)} of {meta['n_unique_match']} unique matches "
          f"(seed {meta['sample_seed']}); {meta['n_unique_real']} unique real citations in all.")
    print("By Tier 1 status (faithful / unfaithful / unsure-or-blank):")
    for status in sorted({r["status"] for r in real}):
        sub = [r for r in real if r["status"] == status]
        n = {g: sum(r["gold"] == g for r in sub) for g in LABELS}
        print(f"  {status:14s} {len(sub):4d} rows: {n['faithful']} / {n['unfaithful']} / "
              f"{len(sub) - n['faithful'] - n['unfaithful']}")
    flagged = [r for r in real if r["flagged"]]
    print("\nAmong real non-match citations (all included):")
    rate("false flag", sum(r["gold"] == "faithful" for r in flagged),
         sum(r["gold"] in LABELS for r in flagged))
    sampled = [r for r in real if not r["flagged"] and r["gold"] in LABELS]
    print("Among the sampled real matches:")
    rate("missed", sum(r["gold"] == "unfaithful" for r in sampled), len(sampled))
    fp = sum(r["gold"] == "faithful" for r in flagged)
    k, n = sum(r["gold"] == "faithful" for r in sampled), len(sampled)
    if n:
        lo, hi = wilson(k, n)
        est = lambda q: fp / (fp + meta["n_unique_match"] * q) if fp + meta["n_unique_match"] * q else 0.0
        print(f"  FPR weighted to all {meta['n_unique_real']} unique real citations: {est(k / n):.4f} "
              f"[{est(hi):.4f}, {est(lo):.4f}] (bounds from the Wilson interval of the faithful share of the "
              "match sample only; the non-match stratum is a census and is taken as exact)")
    runs = {run for r in real for run in src.get(r["row_id"], {}).get("run_ids", "").split()}
    print(f"\nThe real citations come from {len(runs)} of {len(meta['runs'])} runs. Citations from the same run, "
          "turn or panelist are not independent: the intervals above treat them as if they were.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("build", "score"))
    ap.add_argument("--output-dir", default=DEFAULT_DIR)
    ap.add_argument("--csv", default=None)
    ap.add_argument("--seed", type=int, default=42, help="seed of the corruptions")
    ap.add_argument("--source", choices=SOURCES, default="rep78",
                    help="build from the rep7/rep8 baselines (default) or the current-fingerprint v6 runs")
    ap.add_argument("--match-sample", type=int, default=100, help="v6: how many Tier 1 matches to sample")
    ap.add_argument("--sample-seed", type=int, default=0, help="v6: seed of the match sample and row order")
    args = ap.parse_args()
    name = "tier1_validation_set.csv" if args.source == "rep78" else f"tier1_validation_set_{args.source}.csv"
    csv_path = args.csv or os.path.join(args.output_dir, "analysis", name)
    if args.command == "build":
        build(args.output_dir, csv_path, args.seed, args.source, args.match_sample, args.sample_seed)
    else:
        score(csv_path)


if __name__ == "__main__":
    main()
