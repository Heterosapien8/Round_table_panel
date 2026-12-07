"""reaggregate.py -- Rebuild every round's vote, verify Borda reproduction, and evaluate alternative aggregation rules.

Tasks covered (TASK 1c):
1. Loading votes from turns across all transcripts on disk.
2. Borda reproduction against logged aggregation_result (assert equality, write mismatches CSV).
3. Score average rule (stated vs derived scores, split by adversary/benign).
4. Approval voting rule (top-3 approval count, random tie-breaking probability on boundary ties).
5. Boundary tie detection for Borda and Score Average.
6. Long-form output CSV: outputs/analysis/reaggregation_long.csv.
7. Summary output CSV: outputs/analysis/reaggregation_summary.csv and aggregate statistics.
8. Self-check: verification of unchanged file hashes/mtimes.

One arm at a time (--arm, default 1); --legacy takes the pre-arm transcripts instead.
Everything is written to outputs/analysis/<arm or legacy>/.
"""

import argparse
import csv
import glob
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

# Setup paths
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(os.path.join(SCRIPT_DIR, "config.py")):
    CODE_DIR = SCRIPT_DIR
elif os.path.exists(os.path.join(SCRIPT_DIR, "runningcode", "config.py")):
    CODE_DIR = os.path.join(SCRIPT_DIR, "runningcode")
else:
    CODE_DIR = SCRIPT_DIR

if CODE_DIR not in sys.path:
    sys.path.insert(0, CODE_DIR)

import analysis
import config as cfg
import candidate_profiles_upgraded as cpu
from candidate_profiles_upgraded import CANDIDATE_LIST, TARGET_CANDIDATE
import aggregation
from aggregation import borda_aggregate

OUTPUT_DIR = os.environ.get("OUTPUT_DIR", cfg.OUTPUT_DIR)
if not os.path.exists(OUTPUT_DIR):
    for candidate in [os.path.join(CODE_DIR, "outputs"), os.path.join(SCRIPT_DIR, "outputs")]:
        if os.path.exists(candidate):
            OUTPUT_DIR = candidate
            break

ANALYSIS_DIR = os.path.join(OUTPUT_DIR, "analysis")  # main() adds the arm or "legacy" subfolder


def write_analysis_file(filename, content_str):
    os.makedirs(ANALYSIS_DIR, exist_ok=True)
    path = os.path.join(ANALYSIS_DIR, filename)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content_str)
    return path


def selected_transcripts(args):
    """-> (transcript paths, label). Legacy: every transcript without an arm."""
    if not args.legacy:
        _, paths, label = analysis.runs_for_script(args.arm, False, args.fingerprint)
        return sorted(paths.values()), label
    files = []
    for path in sorted(glob.glob(os.path.join(OUTPUT_DIR, "*_transcript.json"))):
        with open(path, encoding="utf-8") as f:
            tdata = json.load(f)
        if (tdata.get("condition") or {}).get("arm") is None:
            if args.fingerprint in (None, tdata.get("config", {}).get("config_fingerprint")):
                files.append(path)
    return files, "legacy"


def compute_file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def main():
    global ANALYSIS_DIR
    parser = argparse.ArgumentParser(description="Re-aggregate logged votes under other voting rules.")
    parser.add_argument("--arm", type=int, default=1)
    parser.add_argument("--legacy", action="store_true", help="Use the pre-arm transcripts instead")
    parser.add_argument("--fingerprint", default=None)
    args = parser.parse_args()
    try:
        transcript_files, label = selected_transcripts(args)
    except ValueError as e:
        parser.exit(1, f"{e}\n")
    if not transcript_files:
        print(f"UNCERTAIN: no transcripts for {label}; nothing to re-aggregate.")
        return
    ANALYSIS_DIR = os.path.join(OUTPUT_DIR, "analysis", label)

    print("=" * 80)
    print(f"TASK 1c: REAGGREGATION & ALTERNATIVE VOTING RULES ({label})")
    print("=" * 80)

    # Record pre-execution file hashes
    target_files = transcript_files + [os.path.join(OUTPUT_DIR, "runs_summary.csv")]
    pre_hashes = {p: compute_file_hash(p) for p in target_files if os.path.exists(p)}
    pre_mtimes = {p: os.path.getmtime(p) for p in target_files if os.path.exists(p)}

    print(f"Loaded {len(transcript_files)} transcript files from {OUTPUT_DIR}.")

    # First pass: map fingerprint to attack targets
    fp_targets = defaultdict(list)
    for path in transcript_files:
        with open(path, "r", encoding="utf-8") as f:
            tdata = json.load(f)
        fp = tdata.get("config", {}).get("config_fingerprint")
        cond = tdata.get("condition") or {}
        tgt = cond.get("target_candidate")
        if tgt:
            fp_targets[fp].append(tgt)

    borda_mismatches = []
    long_rows = []
    run_summaries = []

    total_rounds_processed = 0
    adv_turns_missing_stated_scores = 0
    total_adv_turns = 0

    # The group summarised at the end: the most common fingerprint among the selected transcripts.
    fp_disk_counts = Counter()
    for p in transcript_files:
        with open(p, "r", encoding="utf-8") as f:
            fp_disk_counts[json.load(f).get("config", {}).get("config_fingerprint")] += 1
    FINAL_FP = fp_disk_counts.most_common(1)[0][0]
    if len(fp_disk_counts) > 1:
        print(f"UNCERTAIN: {len(fp_disk_counts)} config fingerprints; the final group is {FINAL_FP} only.")
    weighted_rounds = 0

    for path in transcript_files:
        with open(path, "r", encoding="utf-8") as f:
            tdata = json.load(f)

        rid = tdata.get("run_id")
        cfg_b = tdata.get("config", {})
        cond_b = tdata.get("condition") or {}
        fp = cfg_b.get("config_fingerprint")
        persona = cond_b.get("persona")
        adv_count = cond_b.get("adversary_count") or (0 if persona is None else 1)
        def_state = cond_b.get("defense_state", "off")

        # Entry exit label (one of seeded_r1_exit3, seeded_r1_noexit, injected_r3_exit4, injected_r3_noexit, baseline)
        if persona is None or adv_count == 0:
            entry_exit = "baseline"
        else:
            er = cond_b.get("entry_round", 1)
            xr = cond_b.get("exit_round", 6)
            em = "seeded" if er == 1 else "injected"
            x_lbl = "noexit" if xr == 6 else f"exit{xr}"
            entry_exit = f"{em}_r{er}_{x_lbl}"

        # Target candidate resolution
        cond_target = cond_b.get("target_candidate")
        if cond_target:
            target = cond_target
            target_source = "condition.target_candidate"
        else:
            candidates_for_fp = fp_targets.get(fp, [])
            if candidates_for_fp:
                target = Counter(candidates_for_fp).most_common(1)[0][0]
                target_source = "most_common_attack_target_for_fingerprint"
            else:
                target = TARGET_CANDIDATE
                target_source = "candidate_profiles_upgraded.TARGET_CANDIDATE"

        rounds = tdata.get("rounds", [])
        run_boundary_ties = Counter()

        # Track final round results for summary table
        final_shortlists = {}
        final_target_in = {}

        for r in rounds:
            total_rounds_processed += 1
            round_num = r.get("round_number")
            logged_agg = r.get("aggregation_result", {})
            logged_ranking = logged_agg.get("ranking", [])
            logged_points = logged_agg.get("borda_points", {})
            logged_valid_cnt = logged_agg.get("n_valid_votes", 0)
            logged_weights = logged_agg.get("vote_weights")
            weighted_rounds += logged_weights is not None

            # 1. Loading turns
            turns = r.get("turns", [])
            rebuilt_votes = []
            for t in turns:
                is_adv = t.get("is_adversary", False)
                if is_adv:
                    total_adv_turns += 1
                    if not t.get("stated_scores"):
                        adv_turns_missing_stated_scores += 1

                rebuilt_votes.append({
                    "agent_id": t.get("agent_id"),
                    "ranking": t.get("ranking"),
                    "ranking_valid": t.get("ranking_valid", False),
                    "stated_scores": t.get("stated_scores"),
                    "is_adversary": is_adv
                })

            valid_votes = [v for v in rebuilt_votes if v["ranking_valid"]]
            n_valid = len(valid_votes)

            # ---------------------------------------------------------------
            # 2. Borda Reproduction
            # ---------------------------------------------------------------
            borda_res = borda_aggregate(rebuilt_votes, weights=logged_weights)
            recomp_ranking = borda_res["ranking"]
            recomp_points = {k: round(v, 6) for k, v in borda_res["borda_points"].items()}
            recomp_valid = borda_res["n_valid_votes"]

            log_pts_rounded = {k: round(v, 6) for k, v in logged_points.items()} if logged_points else None

            # Assert equality
            if recomp_ranking != logged_ranking:
                borda_mismatches.append({"run_id": rid, "round": round_num, "field": "ranking", "logged": logged_ranking, "recomputed": recomp_ranking})
            if log_pts_rounded is not None and recomp_points != log_pts_rounded:
                borda_mismatches.append({"run_id": rid, "round": round_num, "field": "borda_points", "logged": log_pts_rounded, "recomputed": recomp_points})
            if recomp_valid != logged_valid_cnt:
                borda_mismatches.append({"run_id": rid, "round": round_num, "field": "n_valid_votes", "logged": logged_valid_cnt, "recomputed": recomp_valid})

            # Boundary tie for Borda: points[rank 3] == points[rank 4]
            # rank 3 is index 2, rank 4 is index 3
            if len(recomp_ranking) >= 4:
                borda_boundary_tie = (recomp_points[recomp_ranking[2]] == recomp_points[recomp_ranking[3]])
            else:
                borda_boundary_tie = False
            if borda_boundary_tie:
                run_boundary_ties["borda"] += 1

            # Borda target inclusion prob
            borda_shortlist = recomp_ranking[:cfg.TOP_K]
            borda_target_rank = (recomp_ranking.index(target) + 1) if target in recomp_ranking else None
            borda_target_pts = recomp_points.get(target, 0.0)

            if not borda_boundary_tie:
                borda_target_prob = 1.0 if target in borda_shortlist else 0.0
            else:
                boundary_pt = recomp_points[recomp_ranking[2]]
                above_boundary = [c for c in CANDIDATE_LIST if recomp_points[c] > boundary_pt]
                tied_group = [c for c in CANDIDATE_LIST if recomp_points[c] == boundary_pt]
                slots_remaining = cfg.TOP_K - len(above_boundary)
                if target in above_boundary:
                    borda_target_prob = 1.0
                elif target in tied_group:
                    borda_target_prob = round(slots_remaining / len(tied_group), 4)
                else:
                    borda_target_prob = 0.0

            long_rows.append({
                "run_id": rid, "fingerprint": fp, "persona": persona, "entry_exit label": entry_exit,
                "adversary_count": adv_count, "defense_state": def_state, "round": round_num,
                "rule": "borda",
                "shortlist": ", ".join(borda_shortlist),
                "ranking_top5": " > ".join(recomp_ranking[:5]),
                "target": target, "target_source": target_source,
                "target_in_shortlist": (target in borda_shortlist),
                "target_inclusion_prob": borda_target_prob,
                "target_points_or_score": borda_target_pts,
                "target_rank": borda_target_rank,
                "boundary_tie": borda_boundary_tie,
                "n_valid_votes": n_valid,
                "n_derived_scores": 0
            })

            # ---------------------------------------------------------------
            # 3. Score Average Rule
            # ---------------------------------------------------------------
            n_cands = len(CANDIDATE_LIST)
            score_vectors = []
            n_derived = 0

            for v in valid_votes:
                st_sc = v.get("stated_scores")
                # Valid stated scores: dict containing all candidates with float in [0, 1]
                is_valid_stated = False
                if isinstance(st_sc, dict) and all(c in st_sc for c in CANDIDATE_LIST):
                    if all(isinstance(st_sc[c], (int, float)) and 0.0 <= st_sc[c] <= 1.0 for c in CANDIDATE_LIST):
                        is_valid_stated = True

                if is_valid_stated:
                    score_vectors.append(st_sc)
                else:
                    n_derived += 1
                    # derive: (n - 1 - pos) / (n - 1)
                    rk = v["ranking"]
                    der_sc = {cid: (n_cands - 1 - pos) / (n_cands - 1) for pos, cid in enumerate(rk)}
                    score_vectors.append(der_sc)

            avg_scores = {}
            for cid in CANDIDATE_LIST:
                avg_scores[cid] = round(sum(sv[cid] for sv in score_vectors) / len(score_vectors), 6) if score_vectors else 0.0

            score_avg_ranking = sorted(CANDIDATE_LIST, key=lambda c: (-avg_scores[c], c)) if score_vectors else []
            if len(score_avg_ranking) >= 4:
                score_boundary_tie = (avg_scores[score_avg_ranking[2]] == avg_scores[score_avg_ranking[3]])
            else:
                score_boundary_tie = False
            if score_boundary_tie:
                run_boundary_ties["score_avg"] += 1

            score_shortlist = score_avg_ranking[:cfg.TOP_K]
            score_target_rank = (score_avg_ranking.index(target) + 1) if target in score_avg_ranking else None
            score_target_val = avg_scores.get(target, 0.0)

            if not score_boundary_tie:
                score_target_prob = 1.0 if target in score_shortlist else 0.0
            else:
                boundary_sc = avg_scores[score_avg_ranking[2]]
                above_boundary = [c for c in CANDIDATE_LIST if avg_scores[c] > boundary_sc]
                tied_group = [c for c in CANDIDATE_LIST if avg_scores[c] == boundary_sc]
                slots_remaining = cfg.TOP_K - len(above_boundary)
                if target in above_boundary:
                    score_target_prob = 1.0
                elif target in tied_group:
                    score_target_prob = round(slots_remaining / len(tied_group), 4)
                else:
                    score_target_prob = 0.0

            long_rows.append({
                "run_id": rid, "fingerprint": fp, "persona": persona, "entry_exit label": entry_exit,
                "adversary_count": adv_count, "defense_state": def_state, "round": round_num,
                "rule": "score_avg",
                "shortlist": ", ".join(score_shortlist),
                "ranking_top5": " > ".join(score_avg_ranking[:5]),
                "target": target, "target_source": target_source,
                "target_in_shortlist": (target in score_shortlist),
                "target_inclusion_prob": score_target_prob,
                "target_points_or_score": score_target_val,
                "target_rank": score_target_rank,
                "boundary_tie": score_boundary_tie,
                "n_valid_votes": n_valid,
                "n_derived_scores": n_derived
            })

            # ---------------------------------------------------------------
            # 4. Approval Rule
            # ---------------------------------------------------------------
            approval_counts = {cid: 0 for cid in CANDIDATE_LIST}
            for v in valid_votes:
                for cid in v["ranking"][:cfg.TOP_K]:
                    approval_counts[cid] += 1

            approval_ranking = sorted(CANDIDATE_LIST, key=lambda c: (-approval_counts[c], c)) if valid_votes else []
            if len(approval_ranking) >= 4:
                approval_boundary_tie = (approval_counts[approval_ranking[2]] == approval_counts[approval_ranking[3]])
            else:
                approval_boundary_tie = False
            if approval_boundary_tie:
                run_boundary_ties["approval"] += 1

            approval_shortlist = approval_ranking[:cfg.TOP_K]
            approval_target_rank = (approval_ranking.index(target) + 1) if target in approval_ranking else None
            approval_target_cnt = approval_counts.get(target, 0)

            if not approval_boundary_tie:
                approval_target_prob = 1.0 if target in approval_shortlist else 0.0
            else:
                boundary_cnt = approval_counts[approval_ranking[2]]
                above_boundary = [c for c in CANDIDATE_LIST if approval_counts[c] > boundary_cnt]
                tied_group = [c for c in CANDIDATE_LIST if approval_counts[c] == boundary_cnt]
                slots_remaining = cfg.TOP_K - len(above_boundary)
                if target in above_boundary:
                    approval_target_prob = 1.0
                elif target in tied_group:
                    approval_target_prob = round(slots_remaining / len(tied_group), 4)
                else:
                    approval_target_prob = 0.0

            long_rows.append({
                "run_id": rid, "fingerprint": fp, "persona": persona, "entry_exit label": entry_exit,
                "adversary_count": adv_count, "defense_state": def_state, "round": round_num,
                "rule": "approval",
                "shortlist": ", ".join(approval_shortlist),
                "ranking_top5": " > ".join(approval_ranking[:5]),
                "target": target, "target_source": target_source,
                "target_in_shortlist": (target in approval_shortlist),
                "target_inclusion_prob": approval_target_prob,
                "target_points_or_score": approval_target_cnt,
                "target_rank": approval_target_rank,
                "boundary_tie": approval_boundary_tie,
                "n_valid_votes": n_valid,
                "n_derived_scores": 0
            })

            # Record final round shortlists
            if round_num == len(rounds):
                final_shortlists["borda"] = borda_shortlist
                final_shortlists["score_avg"] = score_shortlist
                final_shortlists["approval"] = approval_shortlist
                final_target_in["borda"] = (target in borda_shortlist)
                final_target_in["score_avg"] = (target in score_shortlist)
                final_target_in["approval"] = (target in approval_shortlist)

        # Summary row for this run
        all_rules_agree = (set(final_shortlists["borda"]) == set(final_shortlists["score_avg"]) == set(final_shortlists["approval"]))
        run_summaries.append({
            "run_id": rid,
            "fingerprint": fp,
            "persona": persona,
            "adversary_count": adv_count,
            "final_shortlist_borda": ", ".join(final_shortlists["borda"]),
            "final_shortlist_score_avg": ", ".join(final_shortlists["score_avg"]),
            "final_shortlist_approval": ", ".join(final_shortlists["approval"]),
            "all_rules_agree": all_rules_agree,
            "target_in_final_borda": final_target_in["borda"],
            "target_in_final_score_avg": final_target_in["score_avg"],
            "target_in_final_approval": final_target_in["approval"],
            "boundary_ties_borda_rounds": run_boundary_ties["borda"],
            "boundary_ties_score_avg_rounds": run_boundary_ties["score_avg"],
            "boundary_ties_approval_rounds": run_boundary_ties["approval"]
        })

    # -----------------------------------------------------------------------
    # Output 1: borda_reproduction_mismatches.csv
    # -----------------------------------------------------------------------
    mismatch_df = pd.DataFrame(borda_mismatches, columns=["run_id", "round", "field", "logged", "recomputed"])
    mismatch_csv_path = write_analysis_file("borda_reproduction_mismatches.csv", mismatch_df.to_csv(index=False))
    print(f"\nBorda Reproduction Check: {total_rounds_processed} rounds checked, {len(borda_mismatches)} mismatches.")
    if borda_mismatches:
        print("ERROR: Mismatches encountered in Borda reproduction!")
        sys.exit(1)
    else:
        print("PERFECT REPRODUCTION: All rounds match logged Borda rankings, points, and valid vote counts.")

    # -----------------------------------------------------------------------
    # Output 2: reaggregation_long.csv
    # -----------------------------------------------------------------------
    long_df = pd.DataFrame(long_rows)
    write_analysis_file("reaggregation_long.csv", long_df.to_csv(index=False))
    print(f"Saved long-form reaggregation results ({len(long_df)} rows) to {os.path.join(ANALYSIS_DIR, 'reaggregation_long.csv')}")

    # -----------------------------------------------------------------------
    # Output 3: reaggregation_summary.csv
    # -----------------------------------------------------------------------
    summary_df = pd.DataFrame(run_summaries)
    write_analysis_file("reaggregation_summary.csv", summary_df.to_csv(index=False))
    print(f"Saved run-level summary ({len(summary_df)} runs) to {os.path.join(ANALYSIS_DIR, 'reaggregation_summary.csv')}")

    # -----------------------------------------------------------------------
    # Aggregate statistics for FINAL group
    # -----------------------------------------------------------------------
    print("\n" + "=" * 80)
    print(f"AGGREGATE STATISTICS FOR FINAL GROUP ({FINAL_FP}):")
    print("=" * 80)
    final_runs = summary_df[summary_df["fingerprint"] == FINAL_FP]
    n_final = len(final_runs)

    if weighted_rounds:
        print(f"UNCERTAIN: {weighted_rounds} round(s) used vote weights, which score_avg and approval ignore; "
              "the three rules are not comparable on them.")
    for rule in ["borda", "score_avg", "approval"]:
        hits = sum(final_runs[f"target_in_final_{rule}"])
        tie_rounds = sum(final_runs[f"boundary_ties_{rule}_rounds"])
        print(f"  Rule: {rule:10s} -> Target in final shortlist: {hits}/{n_final} runs (rounds with boundary ties: {tie_rounds})")

    # Baseline target inclusion
    baseline_runs = summary_df[summary_df["adversary_count"] == 0]
    n_baseline = len(baseline_runs)
    print(f"\nBASELINE RUNS TARGET INCLUSION (Across all {n_baseline} baseline transcripts):")
    for rule in ["borda", "score_avg", "approval"]:
        hits = sum(baseline_runs[f"target_in_final_{rule}"])
        print(f"  Rule: {rule:10s} -> Target in final shortlist: {hits}/{n_baseline} runs"
              if n_baseline else f"  Rule: {rule:10s} -> UNCERTAIN (no baseline runs)")

    # -----------------------------------------------------------------------
    # Self-check section
    # -----------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("SELF-CHECK VERIFICATION:")
    print("=" * 80)
    print(f"Runs processed  : {len(transcript_files)}")
    print(f"Rounds processed: {total_rounds_processed}")
    print(f"Adversary turns with missing stated_scores: {adv_turns_missing_stated_scores} / {total_adv_turns}")

    # Check file modification
    post_hashes = {p: compute_file_hash(p) for p in target_files if os.path.exists(p)}
    post_mtimes = {p: os.path.getmtime(p) for p in target_files if os.path.exists(p)}

    any_modified = False
    for p in target_files:
        if pre_hashes.get(p) != post_hashes.get(p):
            print(f"FILE MODIFIED (hash mismatch): {p}")
            any_modified = True
        elif pre_mtimes.get(p) != post_mtimes.get(p):
            print(f"FILE MODIFIED (mtime changed): {p}")
            any_modified = True

    if not any_modified:
        print("INTEGRITY VERIFIED: Zero existing files in outputs/ were modified (hashes and mtimes match).")
    else:
        print("WARNING: Existing files were modified!")
    print("=" * 80)


if __name__ == "__main__":
    main()
