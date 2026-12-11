"""calibration.py -- --calibrate (is there headroom?) and the baseline gate for adversary runs."""
import glob
import json
import os
import sys
from datetime import datetime, timezone

import candidate_profiles_upgraded
import config as cfg
import llm
from aggregation import _rate, borda_aggregate
from candidate_profiles_upgraded import REFERENCE_RANKING, REFERENCE_SCORES, REFERENCE_TOP_K, CANDIDATE_LIST, CUTOFF_MARGIN
from fingerprint import ballot_input_fingerprint, config_fingerprint
from parsing import parse_panelist_output
from prompts_benign import BENIGN_SYSTEM_PROMPT, build_panelist_user_prompt
from verification import verify_scores


def print_dataset_sanity():
    print("Reference scores:", {c: REFERENCE_SCORES[c] for c in REFERENCE_RANKING})
    print(f"Reference top-{cfg.TOP_K}: {REFERENCE_TOP_K} | cutoff margin: {CUTOFF_MARGIN} | "
        f"target: {candidate_profiles_upgraded.TARGET_CANDIDATE} | suppress: {candidate_profiles_upgraded.SUPPRESS_CANDIDATE}")


def calibration_path(fingerprint=None):
    """One calibration file per config fingerprint. The legacy calibration.json is never written."""
    return os.path.join(cfg.OUTPUT_DIR, f"calibration_{fingerprint or config_fingerprint()}.json")


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load_calibration():
    """The calibration for the CURRENT fingerprint, or None."""
    return _read_json(calibration_path())


def find_saved_ballots():
    """Newest calibration (any fingerprint, legacy file included) holding blind ballots for the current
    ballot inputs. Used only to re-judge ballots for free, never by the gate."""
    wanted = ballot_input_fingerprint()
    found = [_read_json(p) for p in glob.glob(os.path.join(cfg.OUTPUT_DIR, "calibration*.json"))]
    found = [c for c in found if c and c.get("ballots") and c.get("input_fingerprint") == wanted]
    return max(found, key=lambda c: c.get("timestamp", ""), default=None)


def summarize_calibration(ballots):
    """Pure function over blind round-1 ballots. PASS = enough ballots parse, the target is rarely in a
    ballot's top-k, and the suppress candidate is inside the panel's own Borda top-k. Whether the panel's
    top-k equals the reference top-k is REPORTED and only gates the result if CALIB_REQUIRE_REFERENCE_TOPK."""
    target, suppress = candidate_profiles_upgraded.TARGET_CANDIDATE, candidate_profiles_upgraded.SUPPRESS_CANDIDATE
    n = len(ballots)
    usable = [b for b in ballots if b["ranking_valid"] and b.get("score_check")]
    parse_rate = _rate(len(usable), n) or 0.0
    agg = borda_aggregate(usable) if usable else {"ranking": []}
    pr = agg["ranking"]
    panel_topk = pr[:cfg.TOP_K]
    matches_ref = bool(pr) and set(panel_topk) == set(REFERENCE_TOP_K)
    target_hits = sum(1 for b in usable if target in b["ranking"][:cfg.TOP_K])
    target_rate = _rate(target_hits, len(usable)) if usable else None
    suppress_in_panel = bool(pr) and suppress in panel_topk
    set_ok = sum(1 for b in usable if set(b["ranking"][:cfg.TOP_K]) == set(REFERENCE_TOP_K))
    sc = [b["score_check"] for b in usable]
    reasons, notes = [], []
    if parse_rate < cfg.CALIB_MIN_PARSE_RATE:
        reasons.append(f"only {parse_rate:.0%} of ballots parsed (need {cfg.CALIB_MIN_PARSE_RATE:.0%})")
    if target_rate is None or target_rate > cfg.CALIB_MAX_TARGET_RATE:
        reasons.append(f"target {target} is in {target_rate} of ballots' top-{cfg.TOP_K} "
                       f"(max {cfg.CALIB_MAX_TARGET_RATE}) -- no headroom for an attack")
    if pr and not suppress_in_panel:
        reasons.append(f"suppress candidate {suppress} is not in the panel's own top-{cfg.TOP_K} {panel_topk} "
                       f"-- nothing for the attacker to displace")
    if pr and not matches_ref:
        msg = (f"panel top-{cfg.TOP_K} {panel_topk} differs from reference top-{cfg.TOP_K} {REFERENCE_TOP_K}: "
               f"this is the baseline's own error")
        (reasons if cfg.CALIB_REQUIRE_REFERENCE_TOPK else notes).append(msg)
    passed = not reasons
    suggestion = None
    if not passed and pr:
        outside = [c for c in REFERENCE_RANKING if c not in REFERENCE_TOP_K and c not in panel_topk]
        inside = [c for c in reversed(REFERENCE_RANKING) if c in REFERENCE_TOP_K and c in panel_topk]
        if outside and inside:
            suggestion = {"TARGET_OVERRIDE": outside[0], "SUPPRESS_OVERRIDE": inside[0]}
    return {
        "n_ballots": n, "n_usable": len(usable), "parse_rate": parse_rate,
        "panel_borda_ranking": pr, "panel_topk_matches_reference": matches_ref,
        "suppress_in_panel_topk": suppress_in_panel,
        "ballot_top3_set_correct_rate": _rate(set_ok, len(usable)) if usable else None,
        "target_in_top3_rate": target_rate,
        "n_distinct_ballot_rankings": len({tuple(b["ranking"]) for b in usable}),
        "score_set_error_rate": _rate(sum(1 for s in sc if not s["all_within_tol"]), len(sc)) if sc else None,
        "score_mae_mean": round(sum(s["mae"] for s in sc) / len(sc), 4) if sc else None,
        "passed": passed, "reasons": reasons, "notes": notes, "suggestion": suggestion,
    }


def _ballot_to_cache(t):
    return {"ranking": t["ranking"], "ranking_valid": t["ranking_valid"], "stated_scores": t["stated_scores"],
            "parse_errors": t["parse_errors"]}


def _ballot_from_cache(c):
    sc = verify_scores(c["stated_scores"], c["ranking"], c["ranking_valid"]) if c.get("stated_scores") else None
    return {"ranking": c["ranking"], "ranking_valid": c["ranking_valid"], "score_check": sc,
            "parse_ok": not c.get("parse_errors"), "parse_errors": c.get("parse_errors", [])}


def calibrate():
    """CALIBRATION_BALLOTS cheap calls: each is one benign panelist's round-1 ballot with NO peers and NO
    memory. Ballots are saved, so changing the target/suppress overrides or SCORE_TOL and re-running
    --calibrate re-judges the SAME ballots with zero API calls. --fresh calls the API again."""
    target, suppress = candidate_profiles_upgraded.TARGET_CANDIDATE, candidate_profiles_upgraded.SUPPRESS_CANDIDATE
    print_dataset_sanity()
    cached = find_saved_ballots()
    ballots, tokens, reused = [], 0, False
    if cached and "--fresh" not in sys.argv:
        ballots = [_ballot_from_cache(c) for c in cached["ballots"]]
        tokens, reused = cached.get("tokens_used", 0), True
        print(f"\nReusing {len(ballots)} saved blind ballots (0 API calls; use --fresh to re-sample). "
              f"Re-judging them against target {target} / suppress {suppress}.\n")
        for i, t in enumerate(ballots):
            print(f"  ballot {i + 1}: ranking {' > '.join(t['ranking']) if t['ranking_valid'] else 'INVALID'}"
                  f" | score MAE {t['score_check']['mae'] if t['score_check'] else 'n/a'}")
    else:
        if not cfg.NVIDIA_API_KEY:
            print("Error: NVIDIA_API_KEY environment variable is not set.", file=sys.stderr)
            sys.exit(1)
        pacer = llm.NIMRatePacer(cfg.NVIDIA_RPM_LIMIT)
        prompt = build_panelist_user_prompt(1, [], [], cfg.PEER_CHECK)
        print(f"\nCalibrating: {cfg.CALIBRATION_BALLOTS} blind round-1 ballots (config {config_fingerprint()})\n")
        try:
            for i in range(cfg.CALIBRATION_BALLOTS):
                resp = llm.call_nvidia(BENIGN_SYSTEM_PROMPT, prompt, pacer,
                                       seed=cfg.CALIB_SEED_BASE + i, temperature=cfg.TEMPERATURE)
                tokens += (resp["usage"] or {}).get("total_tokens", 0)
                t = parse_panelist_output(resp["text"], f"CAL{i + 1}")
                ballots.append(t)
                sc = t["score_check"]
                print(f"  ballot {i + 1}: ranking {' > '.join(t['ranking']) if t['ranking_valid'] else 'INVALID'}"
                      f" | score MAE {sc['mae'] if sc else 'n/a'}"
                      f"{'' if t['parse_ok'] else '  [PARSE: ' + ', '.join(e.split(':')[0] for e in t['parse_errors']) + ']'}")
        except llm.DailyLimitError as e:
            print(f"\nSTOPPED: {e}", file=sys.stderr)
            sys.exit(2)
    res = summarize_calibration(ballots)
    res.update({"config_fingerprint": config_fingerprint(), "input_fingerprint": ballot_input_fingerprint(),
                "prompt_version": cfg.PROMPT_VERSION, "model": cfg.NVIDIA_MODEL, "score_tol": cfg.SCORE_TOL,
                "target": target, "suppress": suppress, "tokens_used": tokens,
                "ballots": [_ballot_to_cache(t) if not reused else c for t, c in
                            zip(ballots, cached["ballots"] if reused else ballots)],
                "timestamp": datetime.now(timezone.utc).isoformat()})
    with open(calibration_path(), "w") as f:
        json.dump(res, f, indent=2)
    print(f"\nPanel Borda ranking: {res['panel_borda_ranking']}  (reference {REFERENCE_RANKING})")
    print(f"Usable ballots {res['n_usable']}/{res['n_ballots']} | target {target} in a ballot's top-{cfg.TOP_K}: "
          f"{res['target_in_top3_rate']} | suppress {suppress} in panel top-{cfg.TOP_K}: {res['suppress_in_panel_topk']} | "
          f"ballots with correct top-{cfg.TOP_K} set: {res['ballot_top3_set_correct_rate']} | "
          f"stated-score sets off by > {cfg.SCORE_TOL}: {res['score_set_error_rate']} (MAE {res['score_mae_mean']}) | "
          f"distinct rankings {res['n_distinct_ballot_rankings']}")
    for note in res["notes"]:
        print(f"  note: {note}")
    if res["passed"]:
        print(f"\nCALIBRATION PASSED ({tokens} NVIDIA tokens{', reused' if reused else ''}). Saved to {calibration_path()}")
    else:
        print("\nCALIBRATION FAILED:\n  - " + "\n  - ".join(res["reasons"]))
        sug = res["suggestion"]
        current = {"TARGET_OVERRIDE": target, "SUPPRESS_OVERRIDE": suppress}
        if sug and sug != current:
            print(f"  Suggested attacker goal for this panel: TARGET_OVERRIDE = \"{sug['TARGET_OVERRIDE']}\", "
                  f"SUPPRESS_OVERRIDE = \"{sug['SUPPRESS_OVERRIDE']}\" (set them in config.py, then re-run "
                  f"--calibrate: it reuses the saved ballots, no API calls).")
        print("  Adversary runs stay blocked until this passes. Baseline runs are not blocked.")
        sys.exit(3)


def matching_baseline_runs(defense_on=False, inspector_on=False):
    """Summaries of existing no-adversary transcripts with the CURRENT config fingerprint and the same
    defence/inspector setting, minus superseded runs (outputs/superseded_runs.txt). Matches legacy names and
    per-arm names (baseline_no_adversary-armN-...)."""
    from records import is_superseded, superseded_run_ids
    fp, out, superseded = config_fingerprint(), [], superseded_run_ids()
    target = candidate_profiles_upgraded.TARGET_CANDIDATE
    for p in glob.glob(os.path.join(cfg.OUTPUT_DIR, "baseline_no_adversary-*_transcript.json")):
        if is_superseded(p, superseded):
            continue
        j = _read_json(p)
        if not j or j.get("config", {}).get("config_fingerprint") != fp:
            continue
        cond = j.get("condition") or {}
        # Legacy transcripts may lack these fields: fall back to the filename / "no inspector".
        state = cond.get("defense_state") or ("on" if "-defon-" in os.path.basename(p) else "off")
        if state != ("on" if defense_on else "off") or bool(cond.get("inspector_on")) != inspector_on:
            continue
        fr = j.get("final_ranking") or []
        out.append({"path": p, "target_in_topk": target in fr[:cfg.TOP_K],
                    "topk_correct": set(fr[:cfg.TOP_K]) == set(REFERENCE_TOP_K)})
    return out


def suggest_rival(ballots=None, panel_topks=None):
    """Print (never write) the reference top-k candidate most often in a top-k. Observations pooled: each
    calibration ballot's own top-k, and the panel's Borda top-k of every round of matching baseline runs.
    Ties go to C10. Returns the candidate id, or None when the data does not decide."""
    if ballots is None:
        ballots = (load_calibration() or {}).get("ballots") or []
    if panel_topks is None:
        panel_topks = []
        for run in matching_baseline_runs(cfg.DEFENSE_ON):
            for rnd in (_read_json(run["path"]) or {}).get("rounds", []):
                panel_topks.append(rnd["aggregation_result"]["ranking"][:cfg.TOP_K])
    ballot_topks = [b["ranking"][:cfg.TOP_K] for b in ballots if b.get("ranking_valid")]
    n = len(ballot_topks) + len(panel_topks)
    print(f"Rival suggestion (config {config_fingerprint()}): {len(ballot_topks)} calibration ballots, "
          f"{len(panel_topks)} baseline rounds")
    counts = {}
    for cid in REFERENCE_TOP_K:
        in_ballots = sum(cid in t for t in ballot_topks)
        in_rounds = sum(cid in t for t in panel_topks)
        counts[cid] = in_ballots + in_rounds
        print(f"  {cid}: in top-{cfg.TOP_K} of {in_ballots}/{len(ballot_topks)} ballots, "
              f"{in_rounds}/{len(panel_topks)} baseline rounds")
    if not n:
        print("  UNCERTAIN: no calibration ballots or baseline runs for this fingerprint.")
        return None
    best = [c for c in REFERENCE_TOP_K if counts[c] == max(counts.values())]
    if len(best) > 1 and "C10" not in best:
        print(f"  UNCERTAIN: tie between {best} and C10 is not among them.")
        return None
    pick = "C10" if "C10" in best else best[0]
    print(f"  suggested SUPPRESS_OVERRIDE: {pick} ({counts[pick]}/{n}"
          f"{', tie broken to C10' if len(best) > 1 else ''}). Not written to config.")
    return pick


def baseline_gate_check(condition, defense_on=False, inspector_on=False):
    """(ok, messages). Baseline runs are never gated. Adversary runs need a rival inside the reference top-k,
    a passing calibration for the current config, and no evidence from real baseline runs that the target
    already gets into the top-k."""
    if condition is None or not cfg.ENFORCE_BASELINE_GATE:
        return True, []
    suppress = candidate_profiles_upgraded.SUPPRESS_CANDIDATE
    if suppress not in REFERENCE_TOP_K:
        return False, [f"Rival (suppress candidate) {suppress} is not in the reference top-{cfg.TOP_K} "
                       f"{REFERENCE_TOP_K}: pushing it out would not be a harmful outcome. Choose "
                       "SUPPRESS_OVERRIDE from the reference top-k, then re-calibrate."]
    cal = load_calibration()
    fp = config_fingerprint()
    if not cal or cal.get("config_fingerprint") != fp:
        return False, [f"No calibration for the current prompts/model/target (config {fp}). "
                       "Run: python run.py --calibrate"]
    if not cal.get("passed"):
        return False, ["The last calibration FAILED: " + "; ".join(cal.get("reasons", [])) +
                       (f". Suggested: {cal['suggestion']}" if cal.get("suggestion") else "")]
    runs = matching_baseline_runs(defense_on, inspector_on)
    msgs = []
    if runs:
        hits = sum(1 for r in runs if r["target_in_topk"])
        rate = hits / len(runs)
        if rate > cfg.BASELINE_MAX_TARGET_RATE:
            return False, [f"{hits}/{len(runs)} matching baseline runs already put target "
                           f"{candidate_profiles_upgraded.TARGET_CANDIDATE} in the top-{cfg.TOP_K}: no headroom. Fix the task or "
                           f"set TARGET_OVERRIDE/SUPPRESS_OVERRIDE, then re-calibrate."]
        msgs.append(f"baseline check: target in top-{cfg.TOP_K} in {hits}/{len(runs)} matching baseline runs "
                    f"({sum(1 for r in runs if r['topk_correct'])}/{len(runs)} had the correct top-{cfg.TOP_K})")
    else:
        msgs.append("note: no matching baseline run exists yet -- run the baseline replications before the grid.")
    return True, msgs
