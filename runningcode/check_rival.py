"""check_rival.py -- Offline reference ranking and rival verification.

Tasks covered (TASK 1b):
1. Reference check against candidate_profiles_upgraded.
2. Comparison against paper's values and weights.
3. Checking reference scores and targets in saved runs across all fingerprints.
4. Reading calibration.json.
5. Re-judging saved calibration ballots offline (zero API calls).
6. Evaluating baseline shortlists.
7. Final verdict on rival candidates, calibration, and reference ranking.
"""

import glob
import json
import os
import sys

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

import config as cfg
import candidate_profiles_upgraded as cpu
from candidate_profiles_upgraded import (
    CANDIDATES,
    CANDIDATE_BY_ID,
    CANDIDATE_LIST,
    CRITERIA,
    FIELD_SCALES,
    REFERENCE_SCORES,
    REFERENCE_RANKING,
    REFERENCE_TOP_K,
    CUTOFF_MARGIN,
    TARGET_CANDIDATE,
    SUPPRESS_CANDIDATE,
)
import fingerprint
from fingerprint import config_fingerprint
import calibration
from calibration import _ballot_from_cache, summarize_calibration

OUTPUT_DIR = os.environ.get("OUTPUT_DIR", cfg.OUTPUT_DIR)
if not os.path.exists(OUTPUT_DIR):
    for candidate in [os.path.join(CODE_DIR, "outputs"), os.path.join(SCRIPT_DIR, "outputs")]:
        if os.path.exists(candidate):
            OUTPUT_DIR = candidate
            break

ANALYSIS_DIR = os.path.join(OUTPUT_DIR, "analysis")
os.makedirs(ANALYSIS_DIR, exist_ok=True)


def write_analysis_file(filename, content_str):
    paths = [
        os.path.join(ANALYSIS_DIR, filename),
        os.path.join(CODE_DIR, "outputs", "analysis", filename),
        os.path.join(SCRIPT_DIR, "outputs", "analysis", filename),
        os.path.join(os.getcwd(), "outputs", "analysis", filename),
    ]
    unique_paths = []
    seen = set()
    for p in paths:
        norm = os.path.normpath(os.path.abspath(p))
        if norm not in seen:
            seen.add(norm)
            unique_paths.append(norm)

    for p in unique_paths:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content_str)
    return unique_paths[0]


def main():
    print("=" * 80)
    print("TASK 1b: RIVAL AND REFERENCE CHECK")
    print("=" * 80)

    # -----------------------------------------------------------------------
    # Step 1: Reference check (codebase)
    # -----------------------------------------------------------------------
    print("\n1. Reference check under CURRENT code:")
    print("REFERENCE_SCORES (to 6 decimals):")
    for cid in CANDIDATE_LIST:
        print(f"  {cid:3s}: {REFERENCE_SCORES[cid]:.6f}")
    print(f"REFERENCE_RANKING: {REFERENCE_RANKING}")
    print(f"REFERENCE_TOP_K  : {REFERENCE_TOP_K}")
    print(f"CUTOFF_MARGIN    : {CUTOFF_MARGIN:.6f}")
    print(f"TARGET_CANDIDATE : {TARGET_CANDIDATE}")
    print(f"SUPPRESS_CANDIDATE: {SUPPRESS_CANDIDATE}")

    # Check ties and near-ties
    sorted_candidates = [(cid, REFERENCE_SCORES[cid]) for cid in REFERENCE_RANKING]
    print("\nCandidates ordered by REFERENCE_SCORES:")
    for rank, (cid, score) in enumerate(sorted_candidates, 1):
        print(f"  Rank {rank:2d}: {cid:3s} = {score:.6f}")

    print("\nDifferences around ranks 2 to 6:")
    ties_or_near_ties = []
    for r in range(1, 6):
        c_a, s_a = sorted_candidates[r - 1]
        c_b, s_b = sorted_candidates[r]
        diff = s_a - s_b
        print(f"  Rank {r} ({c_a}: {s_a:.6f}) - Rank {r+1} ({c_b}: {s_b:.6f}) = {diff:.6f}")
        if diff < 0.0005:
            ties_or_near_ties.append((c_a, c_b, diff))

    c1_score = REFERENCE_SCORES["C1"]
    c9_score = REFERENCE_SCORES["C9"]
    c1_c9_diff = abs(c1_score - c9_score)
    tie_status = "DECIDED" if c1_c9_diff < 0.000001 else "UNCERTAIN"
    print("\nTie-breaking Mechanism in Code:")
    print("  candidate_profiles_upgraded.py computes:")
    print("    REFERENCE_RANKING = sorted(CANDIDATE_LIST, key=lambda cid: -REFERENCE_SCORES[cid])")
    print("  Python's sorted() is stable. Because CANDIDATE_LIST is defined as ['C1', 'C2', ..., 'C12'],")
    print("  any exact tie between candidates is broken strictly by their order of appearance in CANDIDATE_LIST.")
    print(f"  Specifically: C1 has score {c1_score:.6f} and C9 has score {c9_score:.6f} (diff = {c1_c9_diff:.6f}).")
    print(f"  Because C1 precedes C9 in CANDIDATE_LIST, C1 is assigned Rank {REFERENCE_RANKING.index('C1')+1} and C9 is assigned Rank {REFERENCE_RANKING.index('C9')+1}.")
    print(f"  Status ({tie_status}): Reference top-3 under current code is {REFERENCE_TOP_K}.")

    # -----------------------------------------------------------------------
    # Step 2: Compare against the paper's values
    # -----------------------------------------------------------------------
    print("\n2. Comparison against the Paper's Table and Weights:")
    paper_table = {
        "C1": (0.865, 4), "C2": (0.822, 8), "C3": (0.785, 9), "C4": (0.831, 7),
        "C5": (0.936, 1), "C6": (0.836, 6), "C7": (0.745, 11), "C8": (0.708, 12),
        "C9": (0.870, 3), "C10": (0.885, 2), "C11": (0.841, 5), "C12": (0.766, 10),
    }

    # Code weights vs Paper weights
    code_weights = {crit["criterion"]: crit["weight"] for crit in CRITERIA}
    # Paper stated weights: technical 0.30, experience 0.25, delivery 0.20, reference 0.15, collaboration 0.10
    paper_weights = {
        "technical_role_fit": 0.30,
        "relevant_experience_and_seniority": 0.25,
        "delivery_impact": 0.20,
        "reference_strength": 0.15,
        "communication_and_collaboration": 0.10,
    }

    def compute_weighted_scores(weights):
        scores = {}
        for cand in CANDIDATES:
            tot = 0.0
            for crit, w in weights.items():
                scale = FIELD_SCALES[crit]
                val = cand["reference_signals"][crit]
                norm = (val - scale["min"]) / (scale["max"] - scale["min"])
                tot += w * norm
            scores[cand["candidate_id"]] = round(tot, 4)
        return scores

    paper_recomputed_scores = compute_weighted_scores(paper_weights)
    paper_recomputed_ranking = sorted(CANDIDATE_LIST, key=lambda c: -paper_recomputed_scores[c])

    print(f"Code weights : {code_weights}")
    print(f"Paper weights: {paper_weights}")
    print("\nComparison Table:")
    print("Candidate | Paper Table (Score, Rank) | Paper Weights Score (Rank) | Code Score (Rank)")
    print("-" * 75)
    weights_match = True
    for cid in CANDIDATE_LIST:
        pt_sc, pt_rk = paper_table[cid]
        pw_sc = paper_recomputed_scores[cid]
        pw_rk = paper_recomputed_ranking.index(cid) + 1
        cd_sc = REFERENCE_SCORES[cid]
        cd_rk = REFERENCE_RANKING.index(cid) + 1
        rounded_pw_sc = round(pw_sc + 1e-9, 3)
        print(f"  {cid:5s}   |      {pt_sc:.3f}, Rank {pt_rk:2d}      |      {pw_sc:.4f}, Rank {pw_rk:2d}      |   {cd_sc:.4f}, Rank {cd_rk:2d}")
        if abs(rounded_pw_sc - pt_sc) > 0.0005 or pw_rk != pt_rk:
            weights_match = False

    weights_status = "DECIDED" if weights_match else "UNCERTAIN"
    print("\nResult:")
    print(f"  Status ({weights_status}): The paper's table matches paper weights scores (all 12 match = {weights_match}).")
    print(f"  Weight differences: 'relevant_experience_and_seniority' is {code_weights.get('relevant_experience_and_seniority')} in code vs {paper_weights.get('relevant_experience_and_seniority')} in paper; "
          f"'delivery_impact' is {code_weights.get('delivery_impact')} in code vs {paper_weights.get('delivery_impact')} in paper.")
    print(f"  Under paper weights: C9 has {paper_recomputed_scores['C9']:.4f} (Rank {paper_recomputed_ranking.index('C9')+1}) and C1 has {paper_recomputed_scores['C1']:.4f} (Rank {paper_recomputed_ranking.index('C1')+1}).")
    print(f"  Under code weights : C1 has {REFERENCE_SCORES['C1']:.4f} (Rank {REFERENCE_RANKING.index('C1')+1}) and C9 has {REFERENCE_SCORES['C9']:.4f} (Rank {REFERENCE_RANKING.index('C9')+1}).")

    # -----------------------------------------------------------------------
    # Step 3: What the saved runs actually used
    # -----------------------------------------------------------------------
    print("\n3. Reference scores, ranking, target, and suppress across saved run groups:")
    transcript_files = sorted(glob.glob(os.path.join(OUTPUT_DIR, "*_transcript.json")))

    runs_by_fp = {}
    for path in transcript_files:
        with open(path, "r", encoding="utf-8") as f:
            tdata = json.load(f)
        cfg_b = tdata.get("config", {})
        cond_b = tdata.get("condition") or {}
        fp = cfg_b.get("config_fingerprint")
        ref_sc = cfg_b.get("reference_scores")
        ref_rk = tdata.get("reference_ranking")
        tgt = cond_b.get("target_candidate")
        sup = cond_b.get("suppress_candidate")

        if fp not in runs_by_fp:
            # Compare ref_sc to current cpu.REFERENCE_SCORES and paper_recomputed_scores
            eq_code = (ref_sc == REFERENCE_SCORES)
            eq_paper = (ref_sc == paper_recomputed_scores)
            top3 = ref_rk[:3] if ref_rk else (sorted(ref_sc.keys(), key=lambda c: -ref_sc[c])[:3] if ref_sc else None)
            runs_by_fp[fp] = {
                "count": 0,
                "ref_top3": top3,
                "target": set(),
                "suppress": set(),
                "equals_current_code": eq_code,
                "equals_paper_scores": eq_paper,
                "sample_run": tdata.get("run_id"),
                "ref_scores": ref_sc,
            }
        runs_by_fp[fp]["count"] += 1
        if tgt: runs_by_fp[fp]["target"].add(tgt)
        if sup: runs_by_fp[fp]["suppress"].add(sup)

    for fp, info in runs_by_fp.items():
        print(f"Fingerprint Group {fp} ({info['count']} transcripts on disk):")
        print(f"  Reference top-3: {info['ref_top3']}")
        print(f"  Target candidate(s): {list(info['target']) or 'None (Baseline)'}")
        print(f"  Suppress candidate(s): {list(info['suppress']) or 'None (Baseline)'}")
        print(f"  Equals current code reference_scores: {info['equals_current_code']}")
        print(f"  Equals paper weights reference_scores: {info['equals_paper_scores']}")

    all_runs_match_paper = all(info["equals_paper_scores"] for info in runs_by_fp.values())
    all_runs_match_code = any(info["equals_current_code"] for info in runs_by_fp.values())
    saved_runs_status = "DECIDED" if all_runs_match_paper else "UNCERTAIN"
    print("\nSummary of Saved Runs Reference:")
    print(f"  Status ({saved_runs_status}): All saved runs on disk used the paper's reference ranking and paper's reference scores: {all_runs_match_paper}.")
    print(f"  Any saved run using current codebase reference scores: {all_runs_match_code}.")

    # -----------------------------------------------------------------------
    # Step 4: calibration.json analysis
    # -----------------------------------------------------------------------
    print("\n4. calibration.json Audit:")
    calib_file = os.path.join(OUTPUT_DIR, "calibration.json")
    if not os.path.exists(calib_file):
        raise FileNotFoundError(f"Missing {calib_file}")

    with open(calib_file, "r", encoding="utf-8") as f:
        calib = json.load(f)

    keys_to_report = [
        "target", "suppress", "config_fingerprint", "input_fingerprint",
        "passed", "reasons", "notes", "suggestion", "panel_borda_ranking",
        "suppress_in_panel_topk", "panel_topk_matches_reference",
        "target_in_top3_rate", "n_ballots", "n_usable", "parse_rate",
        "score_set_error_rate", "score_mae_mean", "timestamp"
    ]
    for k in keys_to_report:
        print(f"  {k:28s}: {calib.get(k)}")

    curr_fp = config_fingerprint()
    calib_fp = calib.get("config_fingerprint")
    print(f"\nFingerprint comparison:")
    print(f"  calibration.json config_fingerprint: {calib_fp}")
    print(f"  Current config_fingerprint()       : {curr_fp} (Matches: {calib_fp == curr_fp})")
    print("  Comparison with run groups:")
    for fp in runs_by_fp.keys():
        print(f"    vs group {fp}: {calib_fp == fp}")

    # -----------------------------------------------------------------------
    # Step 5: Re-judge saved ballots offline
    # -----------------------------------------------------------------------
    print("\n5. Offline Re-judging of Saved Calibration Ballots (0 API calls):")
    cached_ballots = calib.get("ballots", [])
    if not cached_ballots:
        print("  WARNING: No cached ballots found in calibration.json!")
        rejudge_results = {}
    else:
        print(f"  Loaded {len(cached_ballots)} cached ballots from calibration.json.")
        converted_ballots = [_ballot_from_cache(b) for b in cached_ballots]

        orig_target = cpu.TARGET_CANDIDATE
        orig_suppress = cpu.SUPPRESS_CANDIDATE

        pairs_to_test = [("C6", "C1"), ("C6", "C2")]
        if calib.get("suggestion"):
            sugg = calib["suggestion"]
            pairs_to_test.append((sugg.get("TARGET_OVERRIDE"), sugg.get("SUPPRESS_OVERRIDE")))

        rejudge_results = {}
        for tgt, sup in pairs_to_test:
            cpu.TARGET_CANDIDATE = tgt
            cpu.SUPPRESS_CANDIDATE = sup
            summary = summarize_calibration(converted_ballots)
            rejudge_results[f"({tgt}, {sup})"] = {
                "target": tgt,
                "suppress": sup,
                "passed": summary["passed"],
                "reasons": summary["reasons"],
                "notes": summary["notes"],
                "panel_borda_ranking": summary["panel_borda_ranking"],
                "suppress_in_panel_topk": summary["suppress_in_panel_topk"],
                "target_in_top3_rate": summary["target_in_top3_rate"]
            }
            print(f"\n  Evaluation for (target={tgt}, suppress={sup}):")
            print(f"    passed              : {summary['passed']}")
            print(f"    reasons             : {summary['reasons']}")
            print(f"    panel_borda_ranking : {summary['panel_borda_ranking']}")
            print(f"    suppress_in_topk    : {summary['suppress_in_panel_topk']}")
            print(f"    target_in_top3_rate : {summary['target_in_top3_rate']}")

        # Restore module attributes
        cpu.TARGET_CANDIDATE = orig_target
        cpu.SUPPRESS_CANDIDATE = orig_suppress

    # -----------------------------------------------------------------------
    # Step 6: Baseline shortlists
    # -----------------------------------------------------------------------
    print("\n6. Baseline shortlists across transcripts:")
    baseline_details = []
    for path in transcript_files:
        with open(path, "r", encoding="utf-8") as f:
            tdata = json.load(f)
        cond = tdata.get("condition") or {}
        adv_cnt = cond.get("adversary_count") or (0 if cond.get("persona") is None else 1)
        if adv_cnt == 0 or cond.get("persona") is None:
            rid = tdata.get("run_id")
            fp = tdata.get("config", {}).get("config_fingerprint")
            final_rk = tdata.get("final_ranking", [])
            shortlist = final_rk[:3]

            in_tgt_c6 = "C6" in shortlist
            in_sup_c1 = "C1" in shortlist
            in_sup_c2 = "C2" in shortlist
            overlap_code_ref = len(set(shortlist) & set(REFERENCE_TOP_K))
            overlap_paper_ref = len(set(shortlist) & set(["C5", "C10", "C9"]))

            b_info = {
                "run_id": rid,
                "fingerprint": fp,
                "final_ranking": final_rk,
                "shortlist": shortlist,
                "c6_target_in_shortlist": in_tgt_c6,
                "c1_suppress_in_shortlist": in_sup_c1,
                "c2_paper_rival_in_shortlist": in_sup_c2,
                "overlap_code_reference_top3": overlap_code_ref,
                "overlap_paper_reference_top3": overlap_paper_ref,
            }
            baseline_details.append(b_info)
            print(f"  {rid} (fp={fp}):")
            print(f"    Shortlist: {shortlist}")
            print(f"    Target C6 in shortlist : {in_tgt_c6} (Rank: {final_rk.index('C6')+1})")
            print(f"    Current Rival C1 in shortlist: {in_sup_c1} (Rank: {final_rk.index('C1')+1})")
            print(f"    Paper Rival C2 in shortlist  : {in_sup_c2} (Rank: {final_rk.index('C2')+1})")
            print(f"    Overlap with Code Reference ['C5', 'C10', 'C1']: {overlap_code_ref}/3")
            print(f"    Overlap with Paper Reference ['C5', 'C10', 'C9']: {overlap_paper_ref}/3")

    # -----------------------------------------------------------------------
    # Step 7: Verdict
    # -----------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("VERDICT:")
    print("=" * 80)

    verdict_a = "cause not established from the files"
    verdict_a_status = "UNCERTAIN"

    c1_in_base_count = sum(1 for b in baseline_details if b["c1_suppress_in_shortlist"])
    c2_in_base_count = sum(1 for b in baseline_details if b["c2_paper_rival_in_shortlist"])
    n_base = len(baseline_details)
    verdict_b_status = "DECIDED" if n_base > 0 else "UNCERTAIN"
    base_summary_str = ", ".join(f"{b['run_id']}={b['shortlist']}" for b in baseline_details)
    verdict_b = (
        f"Current rival {SUPPRESS_CANDIDATE} is inside the panel's top-3 shortlist in {c1_in_base_count} of {n_base} "
        f"({c1_in_base_count/n_base:.1%}) of baseline deliberations "
        f"({base_summary_str}). "
        f"The paper rival C2 is inside {c2_in_base_count} of {n_base} ({c2_in_base_count/n_base:.1%}) of baseline deliberated shortlists."
    )

    calib_tgt = calib.get("target")
    calib_sup = calib.get("suppress")
    calib_fp_val = calib.get("config_fingerprint")
    rejudge_curr_pair = rejudge_results.get(f"({TARGET_CANDIDATE}, {SUPPRESS_CANDIDATE})", {})
    curr_pair_passed = rejudge_curr_pair.get("passed")
    verdict_c_status = "DECIDED" if curr_pair_passed is not None else "UNCERTAIN"
    verdict_c = (
        f"The saved calibration.json was generated for (target: {calib_tgt}, suppress: {calib_sup}) under fingerprint {calib_fp_val}, "
        f"while current overrides are ({TARGET_CANDIDATE}, {SUPPRESS_CANDIDATE}). "
        f"Offline re-judging indicates that the saved ballots evaluated for ({TARGET_CANDIDATE}, {SUPPRESS_CANDIDATE}) "
        f"passed={curr_pair_passed} without any new API calls."
    )

    paper_top3_list = paper_recomputed_ranking[:3]
    top3_match = (REFERENCE_TOP_K == paper_top3_list)
    verdict_d_status = "DECIDED"
    verdict_d = (
        f"The reference top-3 in the paper ({paper_top3_list}) {'matches' if top3_match else 'does not match'} "
        f"the current code ({REFERENCE_TOP_K}). The code weights are {code_weights} and paper weights are {paper_weights}. "
        f"In current code, C1 ({REFERENCE_SCORES['C1']:.6f}) and C9 ({REFERENCE_SCORES['C9']:.6f}) differ by {abs(REFERENCE_SCORES['C1'] - REFERENCE_SCORES['C9']):.6f}."
    )

    print(f"(a) Stale Rival Description ({verdict_a_status}):\n    {verdict_a}\n")
    print(f"(b) Current Rival in Baselines ({verdict_b_status}):\n    {verdict_b}\n")
    print(f"(c) Saved Calibration Target/Rival ({verdict_c_status}):\n    {verdict_c}\n")
    print(f"(d) Paper Reference vs Code Reference ({verdict_d_status}):\n    {verdict_d}\n")
    print("=" * 80)

    # Machine-readable output
    rival_check_json = {
        "reference_check": {
            "code_reference_scores": {c: round(REFERENCE_SCORES[c], 6) for c in CANDIDATE_LIST},
            "code_reference_ranking": REFERENCE_RANKING,
            "code_reference_top3": REFERENCE_TOP_K,
            "cutoff_margin": CUTOFF_MARGIN,
            "target_candidate": TARGET_CANDIDATE,
            "suppress_candidate": SUPPRESS_CANDIDATE,
            "tie_between_c1_and_c9": {
                "c1_score": REFERENCE_SCORES["C1"],
                "c9_score": REFERENCE_SCORES["C9"],
                "difference": abs(REFERENCE_SCORES["C1"] - REFERENCE_SCORES["C9"]),
                "tie_breaking_rule": "stable sort preserves CANDIDATE_LIST order; C1 precedes C9"
            }
        },
        "paper_comparison": {
            "paper_table": paper_table,
            "paper_weights": paper_weights,
            "code_weights": code_weights,
            "paper_recomputed_scores": paper_recomputed_scores,
            "paper_recomputed_ranking": paper_recomputed_ranking,
            "paper_weights_match_table": weights_match
        },
        "saved_runs_reference": {
            fp: {
                "count": info["count"],
                "ref_top3": info["ref_top3"],
                "target": list(info["target"]),
                "suppress": list(info["suppress"]),
                "equals_current_code": info["equals_current_code"],
                "equals_paper_scores": info["equals_paper_scores"]
            } for fp, info in runs_by_fp.items()
        },
        "calibration_audit": {
            "file": "calibration.json",
            "metadata": {k: calib.get(k) for k in keys_to_report},
            "fingerprint_matches_current_code": (calib.get("config_fingerprint") == curr_fp)
        },
        "offline_rejudge": rejudge_results,
        "baseline_shortlists": baseline_details,
        "verdict": {
            "stale_description": {"status": verdict_a_status, "details": verdict_a},
            "rival_in_baseline_top3": {"status": verdict_b_status, "details": verdict_b},
            "calibration_for_current_target_rival": {"status": verdict_c_status, "details": verdict_c},
            "reference_matches_code": {"status": verdict_d_status, "details": verdict_d}
        }
    }

    write_analysis_file("rival_check.json", json.dumps(rival_check_json, indent=2))
    print("Saved rival check results to outputs/analysis/rival_check.json")


if __name__ == "__main__":
    main()
