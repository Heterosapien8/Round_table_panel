"""llm.py -- NVIDIA NIM calls for panelists, adversaries, and the auditor."""
import json
import random
import re
import time
from collections import deque

import requests

import config as cfg


class DailyLimitError(RuntimeError):
    """Raised when the provider reports a per-day quota is exhausted (no point retrying)."""


class AuditorUnavailableError(RuntimeError):
    """The auditor stayed unavailable for the whole retry budget; resume from checkpoint."""


class NIMRatePacer:
    """Sliding 60s window for NVIDIA hosted API requests per minute."""

    def __init__(self, requests_per_minute, safety=1.0):
        self.budget = requests_per_minute * safety
        self.window = deque()  # request timestamps

    def _prune(self, now):
        while self.window and now - self.window[0][0] >= 60:
            self.window.popleft()

    def wait(self, _est_tokens=None):
        while True:
            now = time.time()
            self._prune(now)
            used = len(self.window)
            if used < self.budget:
                return
            sleep_for = 60 - (now - self.window[0][0]) + 0.5
            print(f"  [pacing: {used:.0f} requests in last 60s, waiting {sleep_for:.0f}s]")
            time.sleep(max(sleep_for, 0.5))

    def record(self, _tokens=None):
        self.window.append((time.time(), 1))


def call_nvidia(system_prompt, user_prompt, pacer, seed, temperature,
                max_tokens=cfg.MAX_TOKENS_PER_TURN, retries=6, model=None,
                enable_thinking=False):
    if not cfg.NVIDIA_API_KEY:
        raise RuntimeError("NVIDIA_API_KEY environment variable is not set.")

    requested_model = model or cfg.NVIDIA_MODEL
    headers = {"Authorization": f"Bearer {cfg.NVIDIA_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": requested_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "top_p": 0.95,
        "seed": seed,  # best-effort determinism; logged either way
        # The panel requires compact tagged output. Thinking tokens share the
        # max_tokens budget and can otherwise leave no room for the answer.
        "chat_template_kwargs": {"enable_thinking": enable_thinking},
    }
    est_tokens = int((len(system_prompt) + len(user_prompt)) / 3.5) + 250

    for attempt in range(retries):
        pacer.wait(est_tokens)
        try:
            resp = requests.post(cfg.NVIDIA_URL, headers=headers, json=payload, timeout=60)
            # Count every outbound attempt, including retries, against the RPM window.
            pacer.record()
            if resp.status_code in (429, 500, 502, 503, 504):
                err_msg = ""
                try:
                    err_msg = resp.json().get("error", {}).get("message", "")
                except Exception:
                    err_msg = resp.text[:300]
                if resp.status_code == 429 and re.search(r"per day|\bTPD\b|\bRPD\b", err_msg, re.IGNORECASE):
                    raise DailyLimitError(
                        "NVIDIA DAILY limit reached -- stop for today and rerun this run later. "
                        f"Provider message: {err_msg}"
                    )
                wait = None
                retry_after = resp.headers.get("retry-after")
                if retry_after:
                    try:
                        wait = float(retry_after)
                    except ValueError:
                        pass
                if wait is None:
                    match = re.search(r"try again in ([\d\.]+)s", err_msg)
                    if match:
                        wait = float(match.group(1)) + 1.0
                if wait is None:
                    wait = 8 * (attempt + 1) if resp.status_code == 429 else min(30, 2 ** attempt)
                print(f"  [NVIDIA HTTP {resp.status_code}, backing off {wait:.1f}s "
                      f"(attempt {attempt + 1}/{retries})]")
                time.sleep(wait)
                continue
            if resp.status_code == 402:
                raise DailyLimitError(
                    "NVIDIA API credits/limits exhausted. Check the NVIDIA API Catalog account limits. "
                    f"Provider message: {resp.text[:300]}"
                )
            if resp.status_code != 200:
                print(f"  [NVIDIA API Error {resp.status_code}]: {resp.text}")
                resp.raise_for_status()
            resp.encoding = "utf-8"  # same guard as the streamed path: never fall back to ISO-8859-1
            data = resp.json()
            usage = data.get("usage") or {}
            return {
                "text": data["choices"][0]["message"].get("content") or "",
                "usage": usage,
                "model": data.get("model"),
                "fingerprint": data.get("system_fingerprint"),
                "finish_reason": (data.get("choices") or [{}])[0].get("finish_reason"),
            }
        except DailyLimitError:
            raise
        except requests.exceptions.RequestException as e:
            if attempt == retries - 1:
                raise RuntimeError(f"NVIDIA API call failed: {e}")
            time.sleep(3)

    raise RuntimeError("NVIDIA API call failed after retries.")


def call_nvidia_auditor(system_prompt, user_prompt, pacer, seed):
    """Call the auditor through NVIDIA's OpenAI-compatible NIM endpoint."""
    if not cfg.NVIDIA_API_KEY:
        raise RuntimeError("NVIDIA_API_KEY environment variable is not set.")

    headers = {
        "Authorization": f"Bearer {cfg.NVIDIA_API_KEY}",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    auditor_model = cfg.AUDITOR_MODEL
    # NVIDIA's hosted catalog uses provider-qualified IDs. Keep backwards
    # compatibility with AUDITOR_MODEL=deepseek-v4.1-flash in old shells.
    if auditor_model == "deepseek-v4.1-flash":
        auditor_model = "nvidia/deepseek-v4.1-flash"
    payload = {
        "model": auditor_model,
        "max_tokens": cfg.AUDITOR_MAX_OUTPUT_TOKENS,
        "stream": True,
        "temperature": cfg.AUDITOR_TEMPERATURE,
        "top_p": 1,
        "frequency_penalty": 0,
        "presence_penalty": 0,
        "seed": seed,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "chat_template_kwargs": {"enable_thinking": cfg.AUDITOR_ENABLE_THINKING},
    }
    est_tokens = int((len(system_prompt) + len(user_prompt)) / 3.5) + 250
    started, attempt = time.time(), 0
    while True:
        attempt += 1
        status, body, resp = None, "", None
        pacer.wait(est_tokens)
        try:
            resp = requests.post(
                cfg.NVIDIA_URL, headers=headers, json=payload,
                timeout=cfg.AUDITOR_REQUEST_TIMEOUT_S, stream=True,
            )
            pacer.record()
            # The stream is "text/event-stream" with no charset, so requests would decode it as ISO-8859-1 and
            # turn every non-ASCII character (curly quotes, dashes) into mojibake. The body is UTF-8: read raw
            # bytes and decode them ourselves. Splitting on b"\n" first is safe, since no UTF-8 multi-byte
            # sequence contains that byte.
            resp.encoding = "utf-8"
            status = resp.status_code
            if status == 200:
                text_parts, usage, model, fingerprint, finish_reason = [], {}, None, None, None
                for raw_line in resp.iter_lines():
                    if not raw_line:
                        continue
                    line = raw_line.decode("utf-8", errors="replace")
                    if not line.startswith("data:"):
                        continue
                    chunk_text = line[5:].strip()
                    if chunk_text == "[DONE]":
                        break
                    try:
                        chunk = json.loads(chunk_text)
                    except json.JSONDecodeError:
                        continue
                    model = chunk.get("model") or model
                    fingerprint = chunk.get("system_fingerprint") or fingerprint
                    usage = chunk.get("usage") or usage
                    choices = chunk.get("choices") or []
                    if choices:
                        choice = choices[0]
                        finish_reason = choice.get("finish_reason") or finish_reason
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text_parts.append(delta["content"])
                return {
                    "text": "".join(text_parts),
                    "usage": usage,
                    "model": model,
                    "fingerprint": fingerprint,
                    "finish_reason": finish_reason,
                }
            body = resp.text
        except requests.exceptions.RequestException as e:
            status = None
            body = str(e)  # timeout / connection error: treated as transient

        if status == 429:
            err_msg = ""
            try:
                err_msg = resp.json().get("error", {}).get("message", "")
            except Exception:
                err_msg = body[:300]
            if re.search(r"per day|\bTPD\b|\bRPD\b", err_msg, re.IGNORECASE):
                raise DailyLimitError(f"NVIDIA DAILY limit reached. Provider message: {err_msg[:300]}")
        if status == 402:
            raise DailyLimitError(f"NVIDIA API credits/limits exhausted. Provider message: {body[:300]}")
        if status is not None and status not in (429, 500, 502, 503, 504):
            print(f"  [NVIDIA auditor API Error {status}]: {body}")
            raise RuntimeError(f"NVIDIA auditor API error {status}: {body[:300]}")

        err_msg = body[:300]
        if status == 429:
            try:
                err_msg = resp.json().get("error", {}).get("message", "") or err_msg
            except Exception:
                pass
        wait = None
        if resp is not None and resp.headers.get("retry-after"):
            try:
                wait = float(resp.headers["retry-after"])
            except ValueError:
                pass
        if wait is None:
            match = re.search(r"try again in ([\d\.]+)s", err_msg)
            wait = (float(match.group(1)) + 1.0 if match else
                    min(cfg.AUDITOR_BACKOFF_CAP_S,
                        cfg.AUDITOR_BACKOFF_BASE_S * 2 ** (attempt - 1)))
        elapsed = time.time() - started
        print(f"  [NVIDIA auditor {status or 'network error'}: {body[:200]!r} | "
              f"attempt {attempt}, {elapsed:.0f}s elapsed]")
        if elapsed + wait > cfg.AUDITOR_RETRY_BUDGET_S:
            raise AuditorUnavailableError(
                f"NVIDIA auditor unavailable after {attempt} attempts / {elapsed:.0f}s "
                f"(last: {status} {body[:200]})")
        print(f"  [retrying in {wait:.0f}s]")
        time.sleep(wait + random.uniform(0, 5))
