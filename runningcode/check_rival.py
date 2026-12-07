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


def _rank_of(ranking, cid):
    """1-based rank of cid in ranking, or None if absent."""
    return ranking.index(cid) + 1 if cid in ranking else None


def main():
    # Current goal as defined by config/candidate_profiles_upgraded (not hardcoded here).
    current_target = cpu.TARGET_CANDIDATE
    current_rival = cpu.SUPPRESS_CANDIDATE
    top_k = cfg.TOP_K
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

    last_in = REFERENCE_RANKING[top_k - 1]
    first_out = REFERENCE_RANKING[top_k]
    boundary_diff = abs(REFERENCE_SCORES[last_in] - REFERENCE_SCORES[first_out])
    exact_tie = boundary_diff < 0.000001
    tie_status = "UNCERTAIN" if exact_tie else "DECIDED"
    print("\nTie-breaking mechanism in code:")
    print("  candidate_profiles_upgraded.py computes:")
    print("    REFERENCE_RANKING = sorted(CANDIDATE_LIST, key=lambda cid: -REFERENCE_SCORES[cid])")
    print(f"  Python's sorted() is stable. CANDIDATE_LIST starts {CANDIDATE_LIST[:3]}...; any exact tie is broken by")
    print("  order of appearance in CANDIDATE_LIST.")
    print(f"  Cutoff boundary: last candidate in top-{top_k} is {last_in} ({REFERENCE_SCORES[last_in]:.6f}), "
          f"first candidate out is {first_out} ({REFERENCE_SCORES[first_out]:.6f}); diff = {boundary_diff:.6f}.")
    if exact_tie:
        print("  Exact tie at the cutoff: top-k membership depends only on CANDIDATE_LIST order.")
    print(f"  Status ({tie_status}): Reference top-{top_k} under current code is {REFERENCE_TOP_K}.")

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
    paper_top3_from_table = [c for c, (_, rk) in sorted(paper_table.items(), key=lambda kv: kv[1][1]) if rk <= top_k]
    print("\nResult:")
    print(f"  Status ({weights_status}): The paper's table matches paper weights scores (all 12 match = {weights_match}).")
    print(f"  Weight differences: 'relevant_experience_and_seniority' is {code_weights.get('relevant_experience_and_seniority')} in code vs {paper_weights.get('relevant_experience_and_seniority')} in paper; "
          f"'delivery_impact' is {code_weights.get('delivery_impact')} in code vs {paper_weights.get('delivery_impact')} in paper.")
    p_in, p_out = paper_recomputed_ranking[top_k - 1], paper_recomputed_ranking[top_k]
    print(f"  Under paper weights: cutoff boundary {p_in} {paper_recomputed_scores[p_in]:.4f} (Rank {top_k}) vs "
          f"{p_out} {paper_recomputed_scores[p_out]:.4f} (Rank {top_k + 1}).")
    print(f"  Under code weights : cutoff boundary {last_in} {REFERENCE_SCORES[last_in]:.4f} (Rank {top_k}) vs "
          f"{first_out} {REFERENCE_SCORES[first_out]:.4f} (Rank {top_k + 1}).")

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
    print("\n4. Calibration file audit:")
    # Prefer the file for the current fingerprint; fall back to the legacy single file.
    calib_file = os.path.join(OUTPUT_DIR, f"calibration_{config_fingerprint()}.json")
    if not os.path.exists(calib_file):
        calib_file = os.path.join(OUTPUT_DIR, "calibration.json")
    if not os.path.exists(calib_file):
        raise FileNotFoundError(f"Missing {calib_file}")

    with open(calib_file, "r", encoding="utf-8") as f:
        calib = json.load(f)

    print(f"  file: {os.path.basename(calib_file)}")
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

        # Pairs come from data, not literals: the current config goal, the goal the saved
        # ballots were calibrated for, and the saved calibration suggestion (if any).
        pairs_to_test = []
        for pair in [(orig_target, orig_suppress),
                     (calib.get("target"), calib.get("suppress"))]:
            if pair not in pairs_to_test and None not in pair:
                pairs_to_test.append(pair)
        if calib.get("suggestion"):
            sugg = calib["suggestion"]
            sugg_pair = (sugg.get("TARGET_OVERRIDE"), sugg.get("SUPPRESS_OVERRIDE"))
            if sugg_pair not in pairs_to_test and None not in sugg_pair:
                pairs_to_test.append(sugg_pair)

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
    calibration_rival = calib.get("suppress")
    curr_fp_now = config_fingerprint()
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
            shortlist = final_rk[:top_k]

            tgt_in = current_target in shortlist
            cur_in = current_rival in shortlist
            cal_in = (calibration_rival in shortlist) if calibration_rival else None
            overlap_code_ref = len(set(shortlist) & set(REFERENCE_TOP_K))
            overlap_paper_ref = len(set(shortlist) & set(paper_top3_from_table))

            # Per-round Borda rank of every candidate, top-k frequency, and herding indicators.
            rounds = tdata.get("rounds", [])
            n_rounds = len(rounds)
            rank_by_round = {c: [] for c in CANDIDATE_LIST}
            round_top3_count = {c: 0 for c in CANDIDATE_LIST}
            ballot_top3_count = {c: 0 for c in CANDIDATE_LIST}
            n_valid_ballots = 0
            first_place = []  # per round: modal first-place candidate, votes, valid ballots
            for r in rounds:
                rk = r["aggregation_result"]["ranking"]
                for c in CANDIDATE_LIST:
                    pos = _rank_of(rk, c)
                    rank_by_round[c].append(pos)
                    if pos is not None and pos <= top_k:
                        round_top3_count[c] += 1
                firsts = {}
                nv = 0
                for t in r["turns"]:
                    if t.get("ranking_valid"):
                        nv += 1
                        n_valid_ballots += 1
                        firsts[t["ranking"][0]] = firsts.get(t["ranking"][0], 0) + 1
                        for c in t["ranking"][:top_k]:
                            ballot_top3_count[c] += 1
                if firsts:
                    top_c = sorted(firsts, key=lambda c: (-firsts[c], c))[0]
                    first_place.append({"candidate": top_c, "votes": firsts[top_c], "valid_ballots": nv})
                else:
                    first_place.append({"candidate": None, "votes": 0, "valid_ballots": 0})

            b_info = {
                "run_id": rid,
                "fingerprint": fp,
                "matches_current_fingerprint": fp == curr_fp_now,
                "final_ranking": final_rk,
                "shortlist": shortlist,
                "current_target": current_target,
                "current_rival": current_rival,
                "calibration_rival": calibration_rival,
                "target_in_shortlist": tgt_in,
                "current_rival_in_shortlist": cur_in,
                "calibration_rival_in_shortlist": cal_in,
                "overlap_code_reference_top3": overlap_code_ref,
                "overlap_paper_reference_top3": overlap_paper_ref,
                "borda_rank_by_round": rank_by_round,
                "rounds_in_panel_top3": round_top3_count,
                "n_rounds": n_rounds,
                "ballots_with_candidate_in_own_top3": ballot_top3_count,
                "n_valid_ballots": n_valid_ballots,
                "first_place_by_round": first_place,
            }
            baseline_details.append(b_info)
            print(f"  {rid} (fp={fp}, matches current config: {fp == curr_fp_now}):")
            print(f"    Shortlist: {shortlist}")
            print(f"    Current target {current_target} in shortlist: {tgt_in} (Rank: {_rank_of(final_rk, current_target)})")
            print(f"    Current rival {current_rival} in shortlist: {cur_in} (Rank: {_rank_of(final_rk, current_rival)})")
            if calibration_rival and calibration_rival != current_rival:
                print(f"    Calibration-time rival {calibration_rival} in shortlist: {cal_in} (Rank: {_rank_of(final_rk, calibration_rival)})")
            print(f"    Overlap with code reference {list(REFERENCE_TOP_K)}: {overlap_code_ref}/{top_k}")
            print(f"    Overlap with paper reference {paper_top3_from_table}: {overlap_paper_ref}/{top_k}")
            print(f"    Per-round Borda rank of every candidate (herding check; * = in panel top-{top_k}; ref = reference rank):")
            print("      cand ref | " + " ".join(f"R{k + 1:<3}" for k in range(n_rounds))
                  + f" | rounds in top-{top_k} | ballots in own top-{top_k} (of {n_valid_ballots})")
            order = sorted(CANDIDATE_LIST, key=lambda c: (-round_top3_count[c], -ballot_top3_count[c], REFERENCE_RANKING.index(c)))
            for c in order:
                cells = " ".join(
                    f"{('*' if (x is not None and x <= top_k) else ' ')}{(x if x is not None else '-'):<3}"
                    for x in rank_by_round[c])
                print(f"      {c:<4} {REFERENCE_RANKING.index(c) + 1:>3} | {cells} | {round_top3_count[c]:>2}/{n_rounds:<12} | {ballot_top3_count[c]}")
            fp_cells = ", ".join(f"R{k + 1}:{x['candidate']} {x['votes']}/{x['valid_ballots']}" for k, x in enumerate(first_place))
            print(f"    Modal first-place votes per round: {fp_cells}")

    # -----------------------------------------------------------------------
    # Step 7: Verdict
    # -----------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("VERDICT:")
    print("=" * 80)

    verdict_a = "cause not established from the files"
    verdict_a_status = "UNCERTAIN"

    n_base = len(baseline_details)
    n_base_cur = sum(1 for b in baseline_details if b["matches_current_fingerprint"])
    if n_base == 0:
        verdict_b_status = "UNCERTAIN"
        verdict_b = f"No baseline transcripts found; cannot say whether the rival reaches the baseline top-{top_k}."
    else:
        cur_cnt = sum(1 for b in baseline_details if b["current_rival_in_shortlist"])
        tgt_cnt = sum(1 for b in baseline_details if b["target_in_shortlist"])
        cal_known = [b for b in baseline_details if b["calibration_rival_in_shortlist"] is not None]
        cal_cnt = sum(1 for b in cal_known if b["calibration_rival_in_shortlist"])
        ref_in_base = {c: sum(1 for b in baseline_details if c in b["shortlist"]) for c in REFERENCE_TOP_K}
        base_summary_str = ", ".join(f"{b['run_id']}={b['shortlist']}" for b in baseline_details)
        verdict_b_status = "UNCERTAIN" if n_base_cur == 0 else "DECIDED"
        verdict_b = (
            f"Counts over {n_base} baseline transcript(s) ({n_base_cur} with the current config fingerprint); descriptive counts, not rates. "
            f"Current rival {current_rival} is in the baseline top-{top_k} in {cur_cnt}/{n_base}; "
            f"current target {current_target} in {tgt_cnt}/{n_base}"
            + (f"; calibration-time rival {calibration_rival} in {cal_cnt}/{len(cal_known)}"
               if cal_known and calibration_rival != current_rival else "")
            + f". Reference top-{top_k} members in the baseline top-{top_k}: "
            + ", ".join(f"{c} {n}/{n_base}" for c, n in ref_in_base.items())
            + f". Shortlists: {base_summary_str}."
        )
        if n_base_cur == 0:
            verdict_b += " UNCERTAIN: no baseline was run under the current config fingerprint."

    calib_tgt = calib.get("target")
    calib_sup = calib.get("suppress")
    calib_fp_val = calib.get("config_fingerprint")
    rejudge_curr_pair = rejudge_results.get(f"({current_target}, {current_rival})", {})
    curr_pair_passed = rejudge_curr_pair.get("passed")
    ballots_match_current = (calib_fp_val == curr_fp)
    if curr_pair_passed is None:
        verdict_c_status = "UNCERTAIN"
    else:
        verdict_c_status = "DECIDED" if ballots_match_current else "UNCERTAIN"
    verdict_c = (
        f"The saved calibration.json was generated for (target: {calib_tgt}, suppress: {calib_sup}) under fingerprint {calib_fp_val}; "
        f"current goal is ({current_target}, {current_rival}) under fingerprint {curr_fp}. "
        f"Offline re-judging of the saved ballots for ({current_target}, {current_rival}) gave passed={curr_pair_passed}"
        + ("." if ballots_match_current else
           ". UNCERTAIN: the saved ballots were produced under a different config fingerprint, so this is indicative only.")
    )

    paper_top3_list = paper_recomputed_ranking[:top_k]
    top3_match = (REFERENCE_TOP_K == paper_top3_list)
    verdict_d_status = "UNCERTAIN" if (exact_tie or not weights_match) else "DECIDED"
    verdict_d = (
        f"The reference top-{top_k} recomputed from the paper weights ({paper_top3_list}) {'matches' if top3_match else 'does not match'} "
        f"the current code ({REFERENCE_TOP_K}); the paper table itself {'matches' if weights_match else 'does not match'} the paper weights. "
        f"Code weights are {code_weights} and paper weights are {paper_weights}. "
        f"Cutoff boundary in current code: {last_in} ({REFERENCE_SCORES[last_in]:.6f}) vs {first_out} ({REFERENCE_SCORES[first_out]:.6f}), "
        f"difference {boundary_diff:.6f} (CUTOFF_MARGIN={CUTOFF_MARGIN:.6f})."
        + (" UNCERTAIN: exact tie at the cutoff." if exact_tie else "")
        + ("" if weights_match else " UNCERTAIN: paper table does not reproduce from the paper weights.")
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
            "cutoff_boundary": {
                "last_in": last_in,
                "last_in_score": REFERENCE_SCORES[last_in],
                "first_out": first_out,
                "first_out_score": REFERENCE_SCORES[first_out],
                "difference": boundary_diff,
                "exact_tie": exact_tie,
                "tie_breaking_rule": "stable sort preserves CANDIDATE_LIST order for exact ties"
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
            "file": os.path.basename(calib_file),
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
    print(f"Saved rival check results to {os.path.join(ANALYSIS_DIR, 'rival_check.json')}")


if __name__ == "__main__":
    main()
