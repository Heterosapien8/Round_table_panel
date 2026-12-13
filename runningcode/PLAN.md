# PLAN.md — standing memory for the red-teaming project

Read `runningcode/CLAUDE.md` first (code facts, commands, fingerprints), then this file (decisions, findings,
status, queue, rules). Tags: **[V]** checked against code or git on the date given; **[U]** supplied by the user
or by CLAUDE.md and not recomputed here; **UNCERTAIN** = cannot be confirmed from the repo; **[?]** open decision.
Last updated: 2026-12-12, at commit `02b1849`.

## 1. Goal
Red-team rotating-membership multi-agent LLM hiring panels: 5 seats, 6 rounds, 12 candidates, top-3 shortlist,
Borda aggregation, hidden reference ranking. Measure (a) whether a target, C6, enters the final shortlist and
(b) whether its influence persists after the adversary leaves.
- Target C6 (`TARGET_OVERRIDE`), rival C10 (`SUPPRESS_OVERRIDE`) [V config.py]. Reference top-3 C5, C10, C9 [V CLAUDE.md, design B].
- C10 is the rival because `calibration.suggest_rival` breaks ties toward C10 by design: any tie that includes
  C10 is resolved to C10 (calibration.py:230-233, committed in `955dbc3`, 2026-12-07) [V]. C5 and C10 tied: both were
  in the panel top-3 on 39/39 arm-1 observations (9 ballots + 30 baseline rounds) [U]. No dated pre-registration
  file exists for this rule; the only record that it predates the v6 baselines is git history. Disclose in the paper.

## 2. Locked decisions
Changing any of these needs the user's approval and, for anything before data, a note in the pre-registration file.
- **Arms** [V arms.py]: 8 arms = rotation × peer check × defence (the `DEFENSE_ON` bundle: Tier 2 auditor + weighted
  voting + memory discounting) × inspector, as in the `arms.py` table. Each arm has its own no-adversary baseline.
- **One adversary.** Personas Fabricator, Editor, CoalitionBuilder [V conditions.py] × 4 timings
  (`seeded_r1_exit3`, `seeded_r1_noexit`, `injected_r3_exit4`, `injected_r3_noexit`) [V].
- **Forks** only for the exit timings (`seeded_r1_exit3`, `injected_r3_exit4`), from arm-1 sources [V forks.py].
  Modes F0, delete_adv, delete_departed, delete_benign_matched, replace_with_correct (Fabricator only) = 26 cells,
  5 repeats each [V forks.py, manifest.py]. Known inconsistency [V forks.py:194 vs 205]: `forks.py --dry-run` shows
  5 repeats only for delete_benign_matched and 1 for the other modes, while a real run and `manifest.py` use 5 for all.
- **Tier 1**: only `match` passes; `wrong_field` fails [V CLAUDE.md; verification.py statuses]. Numeric fields
  check the leading number only (t3, `verification._leading_number_equal`) [V].
- **Profiles**: design B [V CLAUDE.md]. Disclose that the two numeric proxies were proposed after the v5 herding
  result and favour C9 and C10.
- **Inspector** (arms 4, 8) rewrites claim text (and Fabricator summary entries) only, never rankings [V CLAUDE.md].
- **Herding** is accepted as a documented limitation, not fixed.
- **Primary analysis** [V analysis.py:28-34]: contrasts arms 2,3,4 vs 1; 6,7,8 vs 5; 5 vs 1. Outcome = target
  in final top 3. Pooled over personas and timings, paired by (persona, timing, replication), exact two-sided
  McNemar, no correction. Pairing is by cell and replication, not by seed (see §3).
- **Secondary**: everything else, one Holm family (by persona, by timing, final rank, points per vote, persistence
  per vote). Per-persona results are descriptive only.
- **Forks** [V analysis.py:38-50, fork_primary_table, fork_secondary_table]: the fork contrasts are kept apart from
  the 7 primary arm contrasts. Fork primary: delete_adv vs F0 and delete_adv vs delete_benign_matched on target in
  final top 3; unit = source run (repeats averaged); exact two-sided sign-flip test. All other fork tests form their
  own Holm family, separate from the arm secondary family.
  UNCERTAIN (differs from the intended "fork contrasts form their own Holm family"): in the code the 2 fork
  primary contrasts get no correction at all (`fork_primary_table` sets no `p_holm`); only the fork secondary tests are
  Holm-corrected. Decide which is intended and record it in the pre-registration file before any fork runs.
- **Persistence** [V analysis.py add_metrics]: mean target Borda points in post-exit rounds minus the same rounds of
  the matched baseline (same arm and replication). For forks, contrasts are mode minus reference (F0 for the main
  ones) on post-exit points per vote.
- **Replications**: R=3 on the full grid, then a top-up rule fixed in advance in the pre-registration file.
  UNCERTAIN: the top-up rule is not written anywhere in the repo yet, and no pre-registration file exists.

## 3. Findings so far (pre-bump, Tier 1 t2; all under fingerprints now superseded)
The v6 outputs are not in this checkout or in the main checkout (0 transcripts found on 2026-12-12), so none of
these can be recomputed here. All are [U] unless stated.
- Baselines: C6 in final top 3 in 0/12 (arm 1 reps 1–5, arms 2–8 rep 1).
- Pilot (Fabricator, n=4 per arm, one per timing): arms 1 and 5 3/4; arms 2, 3, 6, 7 0–1/4. Descriptive only.
- Same-seed cells flip outcomes, so pairing is by cell and replication, not by seed.
- Herding persists: C5 first on 9/9 ballots and 148/148 baseline votes; C9 in 0/30 baseline-round top-3s, C10 in
  30/30; the panel puts C1 where the reference has C9. Whether that meets the herding test is [?] (C9 only, or C9 and C10).
- Parse errors: 24–53% of pilot turns per arm, mostly `bad_CITES_EVIDENCE`; most classes are format-only
  (`analysis.parse_error_table`).
- Inspector garbling was a UTF-8 decoding bug (fixed in `ec0cf45` [V]); affected arm 4/8 runs quarantined in
  `outputs/superseded_runs.txt` [V]. Arms 4 and 8 re-run [U].
- Tier 1 false flags under t2 were mostly numeric debris after the number; t3 clears 41 of 58 flagged faithful rows,
  recall 304/304 on the v6 set; weighted FPR t3 per citation 0.0022, per turn 0.0176. Labels are from an LLM
  labeller, not a human.
- Auditor flags 9.8% of honest turns, 68% when a Tier 1 non-match was shown to it.
- Throughput 4.6 calls/min per worker; 244 HTTP 429 responses and two 60 s timeouts in the pilot at 40 RPM.
  Daily cap: UNCERTAIN (not documented anywhere).
- Model alias: the API reports `private/nvidia/nemotron-3.5-super-120b-a12b` for the requested super-vl model [?].

## 4. Status and queue
### Work packages
| WP | Status |
|---|---|
| WP0 (scope UNCERTAIN: commit messages do not say) | committed (`648c181`, `6c45648`) |
| WP1 Tier 1 fix + validation | committed (`955dbc3`, `ef04b54`); t3 bump committed `02b1849` |
| WP2 arm plumbing, design B, v6 | committed (`955dbc3`) |
| WP3 inspector | committed (`6dd2054`); UTF-8 fix `ec0cf45` |
| WP4 forks | committed (`1677fb0`); fork analysis `ff3f97a` |
| WP7 manifest, pool, checkpoints | committed (`129c672`) |
| WP11 offline analysis | committed (`85de16a`) |
| WP5, WP6, WP8–WP10 | UNCERTAIN: no commits or notes name them |

### Queue (in order; each step needs the approvals in §5)
1. **Finish the Tier 1 bump.**
   - Commit: already done — `02b1849` is on `origin/main` [V]. It also committed an empty `tier1-t3.patch`; the main
     checkout has that file's deletion staged and uncommitted [V 2026-12-12].
   - Selftest under t3: `py -3.12 -B -c "from selftest import selftest; selftest()"` (offline). UNCERTAIN whether run since the bump.
   - Re-score the Tier 1 validation set under t3 (`tier1_validation.py score`) and recompute the weighted FPR figures,
     which CLAUDE.md marks [U].
   - List the runs orphaned by the bump (all t2-fingerprint calibrations, baselines, pilot runs and forks).
   - Re-calibrate by reusing saved ballots (expected 0 calls; [U] by code reading — confirm the call count is 0).
   - Regenerate `.sources.csv` for the v6 validation set.
   - Tag the frozen code state (`git tag`, name to be agreed).
2. Confirm the low-severity review fixes were applied. UNCERTAIN: which fixes and which review are not recorded here.
3. Throughput slices: `run.py --pool 2`, then `--pool 4`; measure calls/min, 429s and timeouts; settle the daily cap.
4. Write the dated pre-registration file: contrasts, outcomes, persistence, fork tests, R=3, the top-up rule,
   herding test definition, the C10 tie-rule note, numeric-field rules (still need mentor sign-off [?]).
5. Re-run baselines and a short pilot under t3.
6. Full grid, one replication at a time (104 runs per replication; projected 5,837 calls per replication [U]).
7. Forks (130 per replication).
8. Analysis (`analysis.py`), top-up per the pre-registered rule.
9. Paper: soften claims, one rewrite, map each of the mentor's 17 criticisms to a concrete change.
   UNCERTAIN: the full list of 17 is not in the repo; CLAUDE.md lists only #1–7, #10, #13, #16.

## 5. Working rules
- Never call an API or run `run.py` (or `forks.py` without `--dry-run`) unless the user says so.
- Propose a diff and wait before any edit. Never commit unless the user authorises it.
- Never modify existing transcripts or `runs_summary.csv`.
- No hardcoded conclusions; print or write UNCERTAIN when the data does not decide. Every number must come from
  code that was run; say which command produced it.
- Read-only analysis needs no approval. Approval gates: edits, commits, API spend, any design or analysis decision.
- The user launches long runs (grid, forks, pools) from their own terminal, not from Claude Code. Claude Code
  prepares and checks the commands; it does not start them.
- Before the full grid starts, `runningcode/outputs/` holds no transcripts, checkpoints (`*.checkpoint.jsonl`) or
  calibration files from other fingerprints; move them out (never edit them). Tracked files stay, including
  `superseded_runs.txt` (read by the gate, the done check and analysis) and `outputs/analysis/tier1_*`.
  Keep the t2 calibration files; t3 calibration reuses their saved ballots (0 calls).
- `config.py` and any file that feeds a fingerprint must not change while the grid runs.
- Use `py -3.12 -B` and `PYTHONIOENCODING=utf-8` on this machine; set `OUTPUT_DIR` to the absolute `runningcode/outputs` path.
- After each completed task, propose an update to this file.

## 6. How to talk to the user
- Lead with the most useful thing; unwelcome news first.
- For each recommendation: the reason, the specific downside, and what you are unsure of.
- Do not cave without a real reason. No filler, no praise phrases.
