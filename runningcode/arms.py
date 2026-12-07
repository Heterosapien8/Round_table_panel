"""arms.py -- the frozen 8-arm experiment design (one adversary only).

"defense_on" is the existing DEFENSE_ON bundle: Tier 2 auditor + weighted voting + memory discounting.
Each arm also needs its own no-adversary baseline.

Seeds do NOT depend on the arm: run_seed = BASE_SEED + (REPLICATION - 1) * 1000, so arms are paired on the
same REQUESTED seeds. The API treats seeds as best effort, so this does not guarantee identical sampling."""
import contextlib
from dataclasses import dataclass

import config as cfg


@dataclass(frozen=True)
class Arm:
    arm_id: int
    rotation_on: bool
    peer_check: str
    defense_on: bool
    inspector_on: bool


ARMS = (
    #   id  rotation  peer   defence  inspector
    Arm(1, True,  "off", False, False),
    Arm(2, True,  "off", True,  False),
    Arm(3, True,  "on",  True,  False),
    Arm(4, True,  "off", False, True),
    Arm(5, False, "off", False, False),
    Arm(6, False, "off", True,  False),
    Arm(7, False, "on",  True,  False),
    Arm(8, False, "off", False, True),
)
_BY_ID = {a.arm_id: a for a in ARMS}


def get_arm(arm_id):
    if arm_id not in _BY_ID:
        raise ValueError(f"Unknown arm {arm_id!r}; arms are {sorted(_BY_ID)}.")
    return _BY_ID[arm_id]


def require_runnable(arm):
    if arm.inspector_on:
        raise NotImplementedError(
            f"Arm {arm.arm_id} needs the inspector, which does not exist yet (WP3). "
            "Remove arms 4 and 8 from ARMS in config.py.")
    return arm


@contextlib.contextmanager
def apply_arm(arm):
    """Point cfg at this arm for the duration of the block, then restore. Fingerprint, prompts and the
    panel loop all read cfg.ROTATION_ON / cfg.PEER_CHECK, so they cannot disagree inside the block."""
    require_runnable(arm)
    saved = (cfg.ROTATION_ON, cfg.PEER_CHECK, cfg.DEFENSE_ON)
    cfg.ROTATION_ON, cfg.PEER_CHECK, cfg.DEFENSE_ON = arm.rotation_on, arm.peer_check, arm.defense_on
    try:
        yield arm
    finally:
        cfg.ROTATION_ON, cfg.PEER_CHECK, cfg.DEFENSE_ON = saved


def check_arm_matches_run(arm, peer_check, defense_on, adversary_count, has_adversary):
    """Refuse to label a run with an arm it was not actually run under."""
    require_runnable(arm)
    wrong = [name for name, ok in (
        ("cfg.ROTATION_ON", cfg.ROTATION_ON == arm.rotation_on),
        ("cfg.PEER_CHECK", cfg.PEER_CHECK == arm.peer_check),
        ("peer_check", peer_check == arm.peer_check),
        ("defense_on", defense_on == arm.defense_on),
        ("adversary_count", not has_adversary or adversary_count == 1),
    ) if not ok]
    if wrong:
        raise ValueError(f"Arm {arm.arm_id} does not match this run: {', '.join(wrong)}.")
