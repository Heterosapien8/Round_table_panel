"""journal.py -- the per-run checkpoint: a log of API responses, one JSON line each, written as they arrive.

Resuming replays the run from the start and answers logged calls from the file, so a logged call is never
paid for twice. It covers panel, adversary, auditor and inspector calls. The only call that can be lost is one
whose response had not yet been written when the process died."""
import contextlib
import hashlib
import json
import os

import llm


class CheckpointMismatch(RuntimeError):
    """The log belongs to different settings or prompts; resuming would mix two runs."""


def _read(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return []
    whole = data[:data.rfind(b"\n") + 1]
    if len(whole) != len(data):  # the process died mid-write: drop the partial line
        with open(path, "r+b") as f:
            f.truncate(len(whole))
    return [json.loads(line) for line in whole.splitlines()]


class CallLog:
    def __init__(self):
        self.path, self.calls, self.position = None, [], 0

    @property
    def n_logged(self):
        return len(self.calls)

    def open(self, path, settings, new_run_id):
        """Start or resume the log at path. Returns the run_id to use."""
        records = _read(path)
        if records:
            saved = records[0]
            wrong = sorted(k for k, v in settings.items() if saved.get(k) != v)
            if wrong:
                raise CheckpointMismatch(f"Checkpoint {path} was made under different {', '.join(wrong)}. "
                                         "Delete it to start fresh; refusing to resume into a mixed run.")
        self.path, self.calls, self.position = path, records[1:], 0
        if not records:
            self._append({**settings, "run_id": new_run_id})
        return records[0]["run_id"] if records else new_run_id

    def _append(self, record):
        with open(self.path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def wrap(self, kind, call):
        def logged(system_prompt, user_prompt, pacer, seed, *args, **kwargs):
            if self.path is None:
                return call(system_prompt, user_prompt, pacer, seed, *args, **kwargs)
            prompt = hashlib.sha1(f"{system_prompt}\0{user_prompt}".encode()).hexdigest()
            key = json.dumps([kind, seed, prompt, args, kwargs], sort_keys=True)
            if self.position < len(self.calls):
                record = self.calls[self.position]
                if record["key"] != key:
                    raise CheckpointMismatch(f"Call {self.position + 1} differs from the one in {self.path} "
                                             "(prompts or code changed). Delete the checkpoint to start fresh.")
                self.position += 1
                return record["response"]
            response = call(system_prompt, user_prompt, pacer, seed, *args, **kwargs)
            self._append({"key": key, "response": response})
            return response
        return logged


@contextlib.contextmanager
def recording():
    """Route llm.call_nvidia / llm.call_nvidia_auditor through a CallLog for the duration of one run."""
    log = CallLog()
    saved = llm.call_nvidia, llm.call_nvidia_auditor
    llm.call_nvidia = log.wrap("panel", saved[0])
    llm.call_nvidia_auditor = log.wrap("auditor", saved[1])
    try:
        yield log
    finally:
        llm.call_nvidia, llm.call_nvidia_auditor = saved
