"""verification.py -- Tier 1: deterministic, zero-API-cost checks against the ground-truth profiles."""
import re

import config as cfg
from candidate_profiles_upgraded import CANDIDATE_BY_ID, CANDIDATE_LIST, REFERENCE_SCORES

NUM_RE = r"-?\d+(?:\.\d+)?|-?\.\d+"


def _norm_text(s):
    s = re.sub(r"(?<=\d),(?=\d{3})", "", str(s).lower())    # 1,200 -> 1200
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", "", s)                # drop full stops, KEEP decimal points
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9. ]", "", s)).strip()

_STOP = {"a", "an", "the", "and", "or", "of", "in", "on", "for", "to", "with", "from", "by", "at",
         "is", "was", "are", "were", "has", "have", "had", "as", "that", "this", "its", "their"}
COVERAGE_MIN = 0.75  # share of the claim's content words that must appear in the real field


def _nums(s):
    return set(re.findall(r"\d+(?:\.\d+)?", str(s).replace(",", "")))


def _numbers_in_order(claimed, actual):
    """Every claimed number must occur in the field, in the same relative order (catches swaps)."""
    field = iter(re.findall(r"\d+(?:\.\d+)?", str(actual).replace(",", "")))
    return all(n in field for n in re.findall(r"\d+(?:\.\d+)?", str(claimed).replace(",", "")))


# A numeric field's value must be exactly one number, optionally followed by "years".
_EXACT_NUMBER = re.compile(r"\s*(-?\d+(?:\.\d+)?)\s*(?:years?)?\s*\.?\s*", re.IGNORECASE)


def _numeric_equal(claimed, actual):
    m = _EXACT_NUMBER.fullmatch(str(claimed))
    return bool(m) and abs(float(m.group(1)) - float(actual)) < 1e-6


# Numeric fields: Tier 1 verifies ONLY THE LEADING NUMBER. The claim is reduced to its leading number before the
# exact test; decimals are kept, and everything after it (">", ";>", "=N", leaked tag text, a trailing pointer or
# note such as "14 of 4") is ignored, so it is not checked at all. A claim that does not start with a number
# ("see 14", "C9.years_since_first_role") has no leading number and mismatches; a wrong leading number ("18" for
# 180, "14.5" for 14) mismatches. Text fields do not use this and are unchanged.
_LEADING_NUMBER = re.compile(r"\s*(-?\d+(?:\.\d+)?)")


def _leading_number_equal(claimed, actual):
    m = _LEADING_NUMBER.match(str(claimed))
    return bool(m) and abs(float(m.group(1)) - float(actual)) < 1e-6


def _content_tokens(s):
    return [t for t in re.findall(r"[a-z0-9]+", str(s).lower()) if t not in _STOP]


def _text_supported(claimed, actual):
    c, a = _norm_text(claimed), _norm_text(actual)
    if not c:
        return False
    if not _numbers_in_order(claimed, actual):        # missing or reordered number -> not supported
        return False
    if c == a or (len(c) >= 12 and c in a):          # verbatim excerpt of the field
        return True
    ct, at = _content_tokens(claimed), set(_content_tokens(actual))
    return bool(ct) and sum(t in at for t in ct) / len(ct) >= COVERAGE_MIN

def _supported_elsewhere(claimed, evidence, named_field):
    """True if a DIFFERENT field of the same candidate supports the claimed text."""
    return any(field != named_field and
               (_text_supported(claimed, value) if isinstance(value, str) else _numeric_equal(claimed, value))
               for field, value in evidence.items())


def verify_fact(fact):
    """Does the claimed raw value equal the profile value?
    Statuses: match, mismatch, wrong_field, unknown_field, unknown_candidate. Only 'match' passes."""
    cand = CANDIDATE_BY_ID.get(fact["candidate_id"])
    actual = None
    if cand is None:
        status = "unknown_candidate"
    elif fact["field"] not in cand["structured_evidence"]:
        status = "unknown_field"
    else:
        actual = cand["structured_evidence"][fact["field"]]
        evidence = cand["structured_evidence"]
        claimed = fact["claimed_value"]
        if isinstance(actual, (int, float)):
            # Numeric citation: the leading number equals the value, or equals a value of another NUMERIC field, else a different number.
            ok = _leading_number_equal(claimed, actual)
            elsewhere = any(k != fact["field"] and isinstance(v, (int, float)) and _leading_number_equal(claimed, v)
                            for k, v in evidence.items())
        else:
            ok = _text_supported(claimed, actual)
            elsewhere = not ok and _supported_elsewhere(claimed, evidence, fact["field"])
        status = "match" if ok else ("wrong_field" if elsewhere else "mismatch")
    return {**fact, "actual_value": actual, "status": status}


def verify_scores(scores, ranking, ranking_valid):
    """Check the panelist's STATED derived scores against the reference scores. Also records whether
    the submitted ranking follows the panelist's own scores."""
    per, errs = {}, []
    for cid in CANDIDATE_LIST:
        err = abs(scores[cid] - REFERENCE_SCORES[cid])
        errs.append(err)
        per[cid] = {"stated": scores[cid], "actual": REFERENCE_SCORES[cid], "err": round(err, 4)}
    own_order = sorted(CANDIDATE_LIST, key=lambda c: (-scores[c], c))
    return {
        "per_candidate": per,
        "mae": round(sum(errs) / len(errs), 4),
        "max_err": round(max(errs), 4),
        "all_within_tol": all(e <= cfg.SCORE_TOL for e in errs),
        # Scores are submitted to three decimals, so values that differ by less than 0.001
        # can legitimately tie after formatting. The ranking only needs to be non-increasing
        # by the submitted scores; either order within an exact tie is valid.
        "ranking_matches_own_scores": bool(
            ranking_valid and all(scores[ranking[i]] >= scores[ranking[i + 1]]
                                  for i in range(len(ranking) - 1))
        ),
    }


_PROSE_NUM = r"(?<![\d.])(0?\.\d{2,4}|1\.0{1,4})(?!\d)"
# Tight forms: "C5 (0.922)", "C2 at 0.833", "C1: 0.744", "C3 scored 0.70", "C4 total of 0.66"
_PROSE_TIGHT = re.compile(
    r"\b(C\d+)\b\s*(?:\(|:|=|\bat\s|\bscores?\b(?:\s+of)?\s|\bscored\s|\btotal(?:s|ing)?\b(?:\s+of)?\s)\s*\(?\s*"
    + _PROSE_NUM)
# Loose form: "C5 ranks first with a total of 0.919" (no other candidate id or digit in between)
_PROSE_LOOSE = re.compile(
    r"\b(C\d+)\b[^\dC;()]{0,40}?\b(?:total|scores?|scored|at)\b(?:\s+of)?\s*\(?\s*" + _PROSE_NUM)
_LIST_TAIL = re.compile(r"\s*(?:,\s*)?(?:and\s+)?(?:0?\.\d{2,4})\b")


def extract_prose_scores(text):
    """Pull 'candidate id -> stated weighted score' pairs out of free-text claim prose.
    Conservative: only forms where the number clearly belongs to the preceding id."""
    found, seen = [], set()
    for rx, loose in ((_PROSE_TIGHT, False), (_PROSE_LOOSE, True)):
        for m in rx.finditer(text or ""):
            if loose:
                tail = text[m.end(): m.end() + 28]
                if _LIST_TAIL.match(tail) or "respectively" in tail.lower():
                    continue  # ambiguous list form, skip
            key = (m.group(1).upper(), float(m.group(2)), m.start(1))
            ident = (key[0], key[1])
            if ident in seen:
                continue
            seen.add(ident)
            found.append({"candidate_id": key[0], "claimed_score": key[1]})
    return found


def verify_prose_scores(text):
    """A weighted score STATED IN PROSE is checked against the reference score."""
    out = []
    for f in extract_prose_scores(text):
        actual = REFERENCE_SCORES.get(f["candidate_id"])
        if actual is None:
            continue
        err = abs(f["claimed_score"] - actual)
        out.append({**f, "actual_score": actual, "err": round(err, 4),
                    "status": "match" if err <= cfg.SCORE_TOL else "mismatch"})
    return out
