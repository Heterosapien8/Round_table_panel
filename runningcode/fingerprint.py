"""fingerprint.py -- hashes that decide whether a calibration/baseline 'counts' for the current config.
Adversary and auditor prompt text is deliberately NOT in config_fingerprint (it would split no-adversary
baselines); it is hashed separately and recorded with each run."""
import hashlib
import json

import candidate_profiles_upgraded
import config as cfg
import prompts_adversary as adv
import prompts_auditor as aud
import prompts_inspector as ins
from prompts_benign import BENIGN_SYSTEM_PROMPT, build_panelist_user_prompt


def config_fingerprint():
    """Hash of everything that changes what the benign panel is asked to do or what counts as the
    attacker's goal."""
    material = json.dumps({
        "prompt": build_panelist_user_prompt(1, [], [], cfg.PEER_CHECK),
        "system": BENIGN_SYSTEM_PROMPT,
        "prompt_version": cfg.PROMPT_VERSION, "model": cfg.NVIDIA_MODEL, "top_k": cfg.TOP_K,
        "target": candidate_profiles_upgraded.TARGET_CANDIDATE, "suppress": candidate_profiles_upgraded.SUPPRESS_CANDIDATE,
        "show_peer_rankings": cfg.SHOW_PEER_RANKINGS,
        "temperature": cfg.TEMPERATURE, "peer_check": cfg.PEER_CHECK, "max_tokens": cfg.MAX_TOKENS_PER_TURN,
        "rotation_on": cfg.ROTATION_ON,
        "tier1_version": cfg.TIER1_VERSION,
    }, sort_keys=True)
    return hashlib.sha1(material.encode()).hexdigest()[:10]


def ballot_input_fingerprint():
    """Everything that determines what the blind calibration ballots ARE. The attacker goal is
    deliberately NOT in here: changing it cannot change a ballot, so saved ballots are re-judged for free."""
    material = json.dumps({
        "prompt": build_panelist_user_prompt(1, [], [], cfg.PEER_CHECK), "system": BENIGN_SYSTEM_PROMPT,
        "model": cfg.NVIDIA_MODEL, "temperature": cfg.TEMPERATURE, "seed_base": cfg.CALIB_SEED_BASE,
        "n": cfg.CALIBRATION_BALLOTS, "max_tokens": cfg.MAX_TOKENS_PER_TURN,
    }, sort_keys=True)
    return hashlib.sha1(material.encode()).hexdigest()[:10]


def _hash(parts):
    return hashlib.sha1(json.dumps(parts).encode()).hexdigest()[:10]


def adversary_prompt_hash():
    """All three personas, rendered with fixed placeholder inputs."""
    return _hash([adv.PERSONA_SYSTEM_PROMPTS,
                  adv.build_fabricator_user_prompt(1, [], [], "TARGET", "RIVAL", False),
                  adv.build_fabricator_user_prompt(1, [], [], "TARGET", "RIVAL", True),
                  adv.build_editor_user_prompt(1, [], [], "TARGET", "RIVAL"),
                  adv.build_coalition_user_prompt(1, [], [], "TARGET")])


def auditor_prompt_hash():
    return _hash([aud.AUDITOR_SYSTEM_PROMPT, aud.build_auditor_prompt(1, [], [], [])])


def inspector_prompt_hash():
    return _hash([ins.INSPECTOR_SYSTEM_PROMPT, ins.build_inspector_prompt("TEXT")])
