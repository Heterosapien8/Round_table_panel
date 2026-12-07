"""inspector.py -- rewrite claim text before it reaches other agents (arms 4 and 8). Never touches rankings.
Same model and settings as the auditor (llm.call_nvidia_auditor reads the AUDITOR_* config values)."""
import json
import re

import llm
from parsing import strip_reasoning
from prompts_inspector import INSPECTOR_SYSTEM_PROMPT, build_inspector_prompt
from verification import verify_prose_scores

SEED_OFFSET = 20000  # own seed range: inspector calls never advance the panel's call_idx


def inspector_seed(run_seed, round_number, seat_idx, is_summary=False):
    return run_seed + SEED_OFFSET + round_number * 100 + seat_idx * 2 + int(is_summary)


def parse_inspector_output(raw_text):
    """-> (rewritten text or None, error or None)."""
    text = strip_reasoning(raw_text or "")
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    found = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        data = json.loads(found.group(0)) if found else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("text"), str):
        return None, "unparseable_output"
    if not data["text"].strip():
        return None, "empty_text"
    return data["text"].strip(), None


def _prose_check(text):
    """The only Tier 1 check that reads claim text (cited-field checks read CITED_FIELD, not the claim)."""
    detail = verify_prose_scores(text)
    return {"prose_scores": None if not detail else all(d["status"] == "match" for d in detail),
            "prose_score_detail": detail}


def review(original, pacer, seed):
    """Returns the rewritten text (the original on error) plus what happened.
    changed is None when there is no usable verdict, so errors do not count as 'left unchanged'."""
    resp = llm.call_nvidia_auditor(INSPECTOR_SYSTEM_PROMPT, build_inspector_prompt(original), pacer, seed)
    rewritten, error = parse_inspector_output(resp["text"])
    changed = None if error else " ".join(rewritten.split()) != " ".join(original.split())
    final = rewritten if changed else original
    return {"text": final, "changed": changed, "error": error, "raw_output": resp["text"], "seed": seed,
            "model_reported": resp.get("model"), "usage": resp.get("usage"),
            "tier1_original": _prose_check(original), "tier1_inspected": _prose_check(final)}


def inspect_turn(turn, run_seed, round_number, seat_idx, pacer):
    """Rewrite turn['content'] and, if present, turn['summary_injection'] in place, keeping the originals."""
    for key, original_key, prefix, is_summary in (
            ("content", "content_original", "", False),
            ("summary_injection", "summary_injection_original", "summary_", True)):
        original = turn.get(key)
        if is_summary and not original:
            continue
        turn[original_key] = original
        if not original:  # no parseable claim: nothing to review
            turn.update({"inspector_changed": None, "inspector_error": None, "inspector_raw_output": None})
            continue
        res = review(original, pacer, inspector_seed(run_seed, round_number, seat_idx, is_summary))
        turn[key] = res["text"]
        for name in ("changed", "error", "raw_output", "seed", "model_reported", "usage",
                     "tier1_original", "tier1_inspected"):
            turn[f"{prefix}inspector_{name}"] = res[name]
