"""
run.py -- the ONLY file you run. Matrix mode runs all configured cases for one replication.

Setup (PowerShell):
    $env:NVIDIA_API_KEY="your-nvidia-key"

    python run.py --selftest           # offline checks, no API calls
    python run.py --calibrate --arm 1  # blind ballots for that arm's config; saved ballots are reused
    python run.py                      # matrix mode: persona x 4 timings x ARMS (baselines if no persona)
    python run.py --merge-summaries    # outputs/runs_summary_merged.csv from all summary files
    python run.py --suggest-rival      # offline: print a rival from arm 1 ballots and baselines
    python run.py --pool 4             # 4 workers over outputs/manifest.csv (build it with manifest.py)
    python tripwire.py                 # offline: is the benign panel herding?

Edit settings in config.py, arms in arms.py, prompts in prompts_*.py, profiles in candidate_profiles_upgraded.py.
Baseline gate: adversary runs are refused unless the rival is in the reference top-k, --calibrate has passed
for the current fingerprint, and no matching baseline run already puts the target in the top-k.
"""
import contextlib
import os
import sys

import candidate_profiles_upgraded
import config as cfg
from arms import apply_arm, get_arm
from calibration import baseline_gate_check, calibrate, print_dataset_sanity, suggest_rival
from conditions import (ENTRY_EXIT_KEYS, condition_label_for_count, resolve_run_config,
                        selected_persona)
from llm import AuditorUnavailableError, DailyLimitError, NIMRatePacer
from panel import run_condition
from records import checkpoint_path, existing_transcripts, merge_summaries


def arm_context(arm):
    return contextlib.nullcontext() if arm is None else apply_arm(arm)


def build_cases():
    """-> (persona, [(arm or None, condition, adversary_count, defense_on)]). Raises on bad config."""
    flags = (cfg.PERSONA_FABRICATOR, cfg.PERSONA_EDITOR, cfg.PERSONA_COALITION_BUILDER)
    persona = selected_persona(*flags)
    if not cfg.RUN_CASE_MATRIX:
        count = 0 if persona is None else cfg.ADVERSARY_COUNT
        condition = resolve_run_config(*flags, cfg.ENTRY_EXIT, cfg.REPLICATION, cfg.PEER_CHECK,
                                       1 if persona is None else count)
        return persona, [(None, condition, count, cfg.DEFENSE_ON)]

    if tuple(cfg.ADVERSARY_COUNTS) != (1,):
        raise ValueError("ADVERSARY_COUNTS must be (1,) in matrix mode: the arm design has one adversary. "
                         "Two adversaries are only available with RUN_CASE_MATRIX = False.")
    if not cfg.ARMS or len(set(cfg.ARMS)) != len(cfg.ARMS):
        raise ValueError("ARMS must be a non-empty list of distinct arm ids.")
    arms = [get_arm(a) for a in cfg.ARMS]  # fail on a bad id before any API call
    cases = []
    for arm in arms:
        for entry_exit in (ENTRY_EXIT_KEYS if persona else [None]):
            condition = resolve_run_config(*flags, entry_exit, cfg.REPLICATION, arm.peer_check, 1)
            cases.append((arm, condition, 0 if condition is None else 1, arm.defense_on))
    return persona, cases


def pool_main():
    import manifest
    from pool import run_pool

    def value(flag, default=None):
        i = sys.argv.index(flag) + 1 if flag in sys.argv else len(sys.argv)
        return sys.argv[i] if i < len(sys.argv) else default

    path = os.path.abspath(value("--manifest", manifest.default_path()))
    if not cfg.NVIDIA_API_KEY:
        print("Error: NVIDIA_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)
    try:
        sys.exit(run_pool(path, int(value("--pool", ""))))
    except ValueError as e:
        print(f"Pool error: {e}", file=sys.stderr)
        sys.exit(1)


def main():
    if "--selftest" in sys.argv:
        from selftest import selftest
        selftest()
        return
    if "--calibrate" in sys.argv:
        arm = None
        if "--arm" in sys.argv:
            arm = get_arm(int(sys.argv[sys.argv.index("--arm") + 1]))
        with arm_context(arm):
            calibrate()
        return
    if "--suggest-rival" in sys.argv:
        with apply_arm(get_arm(1)):
            suggest_rival()
        return
    if "--merge-summaries" in sys.argv:
        path, rows = merge_summaries()
        print(f"Wrote {len(rows)} rows to {path}")
        return
    if "--pool" in sys.argv:
        pool_main()
        return

    try:
        persona, cases = build_cases()
    except (TypeError, ValueError) as e:
        print(f"Config error: {e}", file=sys.stderr)
        sys.exit(1)

    if not cfg.NVIDIA_API_KEY:
        print("Error: NVIDIA_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)
    if cfg.NVIDIA_MODEL != cfg.SPEC_MODEL:
        print(f"WARNING: NVIDIA_MODEL={cfg.NVIDIA_MODEL} differs from spec model {cfg.SPEC_MODEL}")

    # Deliberately independent of the arm, so arms are paired on the same requested seeds.
    run_seed = cfg.BASE_SEED + (cfg.REPLICATION - 1) * 1000
    print_dataset_sanity()
    print()
    setup = (f"arms {list(cfg.ARMS)}" if cfg.RUN_CASE_MATRIX else
             f"defense {'ON' if cfg.DEFENSE_ON else 'off'} | peer check {cfg.PEER_CHECK}")
    print(f"Configured execution: {len(cases)} case(s) | persona {persona or 'baseline'} | {setup} | "
          f"replication {cfg.REPLICATION} | seed {run_seed}\n")

    pending = []
    for arm, condition, adversary_count, defense_on in cases:
        label = "baseline_no_adversary" if condition is None else condition_label_for_count(condition, adversary_count)
        name = label if arm is None else f"{label} [arm {arm.arm_id}]"
        with arm_context(arm):
            key = (label, defense_on, cfg.REPLICATION, cfg.PEER_CHECK, None if arm is None else arm.arm_id)
            prior = existing_transcripts(*key)
            unfinished = os.path.exists(checkpoint_path(*key))
        if prior and not unfinished and not cfg.ALLOW_RERUN:
            if len(cases) == 1:
                print(f"A transcript already exists for {name} / defense {'on' if defense_on else 'off'} / "
                      f"replication {cfg.REPLICATION} under the current config fingerprint:\n  {prior[0]}\n"
                      "Change REPLICATION or the condition, or set ALLOW_RERUN = True to repeat it.",
                      file=sys.stderr)
                sys.exit(1)
            print(f"Skipping completed case {name} (replication {cfg.REPLICATION}).")
            continue
        pending.append((arm, condition, adversary_count, defense_on, name))

    if not pending:
        print("All configured cases already have transcripts; nothing to run.")
        return

    # Gate every arm before the first API call.
    checked = set()
    for arm, condition, _, defense_on, name in pending:
        key = None if arm is None else arm.arm_id
        if condition is None or key in checked:
            continue
        checked.add(key)
        with arm_context(arm):
            gate_ok, gate_msgs = baseline_gate_check(condition, defense_on,
                                                     arm is not None and arm.inspector_on)
        prefix = "" if arm is None else f"[arm {arm.arm_id}] "
        for msg in gate_msgs:
            print(prefix + ("BLOCKED: " if not gate_ok else "") + msg,
                  file=sys.stderr if not gate_ok else sys.stdout)
        if not gate_ok:
            print("(Set ENFORCE_BASELINE_GATE = False in config.py to override -- results from an adversary run "
                  "on an invalid baseline are not interpretable.)", file=sys.stderr)
            sys.exit(1)

    pacer = NIMRatePacer(cfg.NVIDIA_RPM_LIMIT)
    for i, (arm, condition, adversary_count, defense_on, name) in enumerate(pending, 1):
        print(f"\n### Case {name} / defense {'ON' if defense_on else 'off'} ({i}/{len(pending)}) ###")
        try:
            with arm_context(arm):
                run_condition(condition, run_seed, cfg.REPLICATION, cfg.TEMPERATURE, cfg.PEER_CHECK,
                              defense_on, pacer, adversary_count, arm)
        except DailyLimitError as e:
            print(f"\nSTOPPED in {name}: {e}\nRerun the same config once the quota resets; logged calls are kept.",
                  file=sys.stderr)
            sys.exit(2)
        except AuditorUnavailableError as e:
            print(f"\nSTOPPED in {name}: {e}\nRerun the same config to resume; logged calls are kept.",
                  file=sys.stderr)
            sys.exit(2)
        except RuntimeError as e:
            print(f"\nRun failed in {name}: {e}\nNo transcript was written; logged calls are kept for a rerun.",
                  file=sys.stderr)
            sys.exit(1)

if __name__ == "__main__":
    main()
