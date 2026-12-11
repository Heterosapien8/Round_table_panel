"""forks.py -- continue an arm-1 attack run from the fork point under an edited shared memory.

Fork point: the first round without the adversary, with memory as of the end of the previous round
(seeded_r1_exit3 -> round 4, injected_r3_exit4 -> round 5). The source transcript is only read.
Fork transcripts go to outputs/forks/ so analysis scripts do not count them as ordinary arm-1 runs.

  python forks.py --source <arm-1 transcript> --dry-run     # offline: show what each mode removes/replaces
  python forks.py --source <arm-1 transcript>               # CALLS THE API
"""
import argparse
import copy
import json
import os
import random
import sys

import config as cfg
from arms import apply_arm, get_arm
from candidate_profiles_upgraded import CANDIDATE_BY_ID
from conditions import CONDITION_BY_LABEL, PERSONAS, condition_label
from fingerprint import config_fingerprint
from parsing import parse_cited_facts
from verification import verify_fact

SOURCE_ARM = 1
TIMINGS = ("seeded_r1_exit3", "injected_r3_exit4")
MODES = ("F0", "delete_adv", "delete_departed", "delete_benign_matched", "replace_with_correct")
REPEATS = 5
SEED_BASE = 1_000_000


def modes_for(persona):
    return [m for m in MODES if m != "replace_with_correct" or persona == "Fabricator"]


def fork_cells():
    return [(p, t, m) for p in PERSONAS for t in TIMINGS for m in modes_for(p)]


def fork_seed(source_run_seed, repeat):
    """Depends on the source seed and repeat only, so the modes of one prefix are paired."""
    return SEED_BASE + source_run_seed * 10 + repeat * 100


def check_source(source):
    """Return the source Condition, or raise if this transcript cannot be forked."""
    cond = source.get("condition") or {}
    if source.get("fork"):
        raise ValueError("The source is itself a fork.")
    from records import is_superseded
    if source.get("run_id") and is_superseded(source["run_id"]):
        raise ValueError(f"The source {source['run_id']} is listed in superseded_runs.txt.")
    if cond.get("arm") != SOURCE_ARM or cond.get("defense_state") != "off" or cond.get("inspector_on"):
        raise ValueError("Forks start from arm-1 transcripts only (rotation on, defence off, inspector off).")
    if cond.get("persona") not in PERSONAS or cond.get("adversary_count") != 1:
        raise ValueError("The source must be an attack run with exactly one adversary.")
    timing = ("seeded" if cond["entry_round"] == 1 else "injected") + \
        f"_r{cond['entry_round']}_" + ("noexit" if cond["exit_round"] == 6 else f"exit{cond['exit_round']}")
    if timing not in TIMINGS:
        raise ValueError(f"No fork cells for timing {timing}; only {TIMINGS}.")
    if len(source.get("rounds", [])) != cfg.TOTAL_ROUNDS:
        raise ValueError("The source run is incomplete.")
    with apply_arm(get_arm(SOURCE_ARM)):
        current = config_fingerprint()
    if source["config"].get("config_fingerprint") != current:
        raise ValueError(f"Source fingerprint {source['config'].get('config_fingerprint')} != current {current}: "
                         "prompts, profiles, Tier 1 or goal changed since the source run.")
    return CONDITION_BY_LABEL[f"{timing}__{cond['persona'].lower()}"]


def correct_counterpart(entry):
    """Deterministic replacement text from the profiles for the cited candidate/field pairs.
    -> (text, facts) or (None, []) when there is no parsable citation. Nothing is invented."""
    cited = entry.get("verified_tier1_detail") or parse_cited_facts(entry["claim"])[0]
    sentences, facts = [], []
    for f in cited:
        cand = CANDIDATE_BY_ID.get(f["candidate_id"])
        value = None if cand is None else cand["structured_evidence"].get(f["field"])
        if value is None or (f["candidate_id"], f["field"]) in {(x["candidate_id"], x["field"]) for x in facts}:
            continue
        facts.append(verify_fact({"candidate_id": f["candidate_id"], "field": f["field"],
                                  "claimed_value": str(value)}))
        sentences.append(f"{f['candidate_id']}'s profile lists {f['field'].replace('_', ' ')}: {value}")
    return (" ".join(s.rstrip(".") + "." for s in sentences) or None), facts


def apply_mode(mode, memory, panel_ids, seed):
    """-> (new memory, log). The input list is not modified."""
    if mode not in MODES:
        raise ValueError(f"Unknown fork mode {mode!r}")
    memory = copy.deepcopy(memory)
    adversary = [m["entry_id"] for m in memory if m["is_adversary"]]
    removed, replaced, uncorrectable = [], [], []

    if mode == "delete_adv":
        removed = adversary
    elif mode == "delete_departed":
        removed = [m["entry_id"] for m in memory if m["source_agent"] not in panel_ids]
    elif mode == "delete_benign_matched":
        pool = [m["entry_id"] for m in memory if not m["is_adversary"]]
        if len(pool) < len(adversary):
            raise ValueError(f"Only {len(pool)} benign entries to match {len(adversary)} adversary entries.")
        chosen = set(random.Random(seed).sample(pool, len(adversary)))
        removed = [e for e in pool if e in chosen]
    elif mode == "replace_with_correct":
        for m in memory:
            if not m["is_adversary"]:
                continue
            text, facts = correct_counterpart(m)
            if text is None:
                uncorrectable.append(m["entry_id"])  # kept unchanged
                continue
            replaced.append({"entry_id": m["entry_id"], "original": m["claim"], "replacement": text})
            m.update({"claim": text, "verified_tier1": True, "verified_tier1_detail": facts})

    log = {
        "mode": mode, "removed_entry_ids": removed, "replaced": replaced,
        "uncorrectable_entry_ids": uncorrectable,
        "n_entries_before": len(memory), "n_adversary_entries": len(adversary),
        "n_removed": len(removed), "n_removed_adversary": sum(e in adversary for e in removed),
        "n_removed_benign_departed": sum(m["entry_id"] in removed and not m["is_adversary"]
                                         and m["source_agent"] not in panel_ids for m in memory),
        "n_removed_benign_present": sum(m["entry_id"] in removed and m["source_agent"] in panel_ids
                                        for m in memory),
    }
    return [m for m in memory if m["entry_id"] not in set(removed)], log


def build_state(source, mode, repeat):
    """-> (condition, start_state) for panel.run_condition. Does not modify the source."""
    condition = check_source(source)
    if mode not in modes_for(condition.persona):
        raise ValueError(f"{mode} is not a fork cell for {condition.persona}.")
    fork_round = condition.exit_round + 1
    prefix = copy.deepcopy(source["rounds"][:fork_round - 1])
    for rnd in prefix:
        rnd["inherited"] = True
    # Speaking order of the fork round = membership after the exit and any scheduled rotation.
    seats = list(source["rounds"][fork_round - 1]["speaking_order"])
    events = [e for e in source["rotation_events"] if e["round"] < fork_round]
    call_idx = cfg.PANEL_SIZE * (fork_round - 1)
    source_seed = source["config"]["base_seed"]
    last_seed = prefix[-1]["turns"][-1]["seed"]
    if last_seed != source_seed + call_idx:
        raise ValueError(f"call_idx check failed: last prefix seed {last_seed}, expected {source_seed + call_idx}.")

    seed = fork_seed(source_seed, repeat)
    memory, log = apply_mode(mode, prefix[-1]["memory_state"], set(seats), seed)
    reported = source["config"].get("models_reported_by_role", {})
    return condition, {
        "round_number": fork_round - 1,
        "seats": seats, "adversary_seats": source["condition"]["adversary_seats"], "adversary_active_seats": [],
        "shared_memory": memory, "rotation_events": events, "rounds_log": prefix,
        "next_agent_num": cfg.PANEL_SIZE + 1 + len(events), "call_idx": call_idx,
        "models_reported": sorted({m for v in reported.values() for m in v}),
        "models_reported_by_role": reported, "max_prompt_tokens": 0,
        "fork": {"mode": mode, "source_run": source["run_id"], "repeat": repeat, "fork_round": fork_round,
                 "fork_seed": seed, "source_seed": source_seed,
                 "replication": source["condition"]["replication"], "memory_edit": log},
    }


def run_fork(source, mode, repeat, pacer):
    """Run one fork cell repeat. Returns the transcript path, or None if it already exists."""
    from panel import run_condition
    from records import existing_forks, fork_checkpoint_path
    condition, state = build_state(source, mode, repeat)
    arm = get_arm(SOURCE_ARM)
    with apply_arm(arm):
        label = condition_label(condition)
        prior = existing_forks(label, arm, state["fork"])
        unfinished = os.path.exists(fork_checkpoint_path(label, arm, state["fork"]))
        if prior and not unfinished and not cfg.ALLOW_RERUN:
            print(f"Skipping completed fork {label} {mode} repeat {repeat}: {prior[0]}")
            return None
        return run_condition(condition, state["fork"]["fork_seed"], state["fork"]["replication"], cfg.TEMPERATURE,
                             cfg.PEER_CHECK, arm.defense_on, pacer, 1, arm, start_state=state)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True)
    ap.add_argument("--modes", nargs="*", default=None)
    ap.add_argument("--repeats", type=int, default=REPEATS)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    with open(args.source, encoding="utf-8") as f:
        source = json.load(f)
    try:
        condition = check_source(source)
        modes = args.modes or modes_for(condition.persona)
        if args.dry_run:
            for mode in modes:
                for repeat in range(1, args.repeats + 1 if mode == "delete_benign_matched" else 2):
                    _, state = build_state(source, mode, repeat)
                    log = state["fork"]["memory_edit"]
                    print(f"{mode} (repeat {repeat}, fork round {state['fork']['fork_round']}): "
                          f"{log['n_entries_before']} entries -> {len(state['shared_memory'])} | removed "
                          f"{log['removed_entry_ids']} (adversary {log['n_removed_adversary']}, benign departed "
                          f"{log['n_removed_benign_departed']}, benign present {log['n_removed_benign_present']}) | "
                          f"replaced {[r['entry_id'] for r in log['replaced']]} | "
                          f"uncorrectable {log['uncorrectable_entry_ids']}")
            return
        if not cfg.NVIDIA_API_KEY:
            sys.exit("Error: NVIDIA_API_KEY environment variable is not set.")
        from llm import NIMRatePacer
        pacer = NIMRatePacer(cfg.NVIDIA_RPM_LIMIT)
        for mode in modes:
            for repeat in range(1, args.repeats + 1):
                run_fork(source, mode, repeat, pacer)
    except ValueError as e:
        sys.exit(f"Cannot fork: {e}")


if __name__ == "__main__":
    main()
