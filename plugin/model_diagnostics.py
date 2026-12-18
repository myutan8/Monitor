"""Read scoped Codex model evidence and run an isolated, on-demand model check."""
import asyncio
from collections import deque
from contextlib import closing, suppress
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
from statistics import median
import subprocess
import sys
import tempfile
import threading
import time
import tomllib

from codex_paths import codex_home
import codex_usage
import dispatch_log
from dsh_control import taskkill_tree
import executables
import model_fingerprint
from run_models import signature

WINDOW = 15 * 60
MAX_ROWS = 8192
PROBE_TIMEOUT = 30
STRESS_TIMEOUT = 75
PROBE_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
STRESS_PROMPTS = (
    "Starting at 12, triple it, add 19, then divide by 5. Compute the sum of the squares of the result's digits. Return only JSON with integer values for result and digit_square_sum.",
    "Take integers from 11 to 27 inclusive that leave remainder 2 when divided by 5. Return only JSON with integer values for their sum and range.",
)
_RECONNECT = re.compile(r"\breconnect(?:ing)?\b|\bretry(?:ing)?\b|\bretrying stream\b", re.I)
_RETRY_NUMBER = re.compile(r"(?:reconnecting|retrying)(?:\s+stream)?(?:\W+attempt)?\W+(\d+)\s*/\s*\d+", re.I)

_PROBE = threading.Lock()
_VALUE = r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}"
_ERRORS = (
    ("quota", re.compile(r"usage_limit_exceeded|workspace_owner_credits_depleted|insufficient_quota|"
                         r"credit balance (?:is |was )?(?:too low|exhausted)", re.I)),
    ("capacity", re.compile(r"selected model is at capacity|model[_ ](?:is[_ ])?at[_ ]capacity|server_overloaded|"
                            r"service_unavailable|temporarily_overloaded|capacity_exhausted|high traffic|\boverloaded(?:_error)?\b|"
                            r'\b(?:http(?:/\d(?:\.\d)?)?|status(?:_code| code)?|code)[\s":=]+(?:503|529)\b', re.I)),
    ("rate_limit", re.compile(r"rate_limit_exceeded|rate.limit reached|too many requests|status(?: code)?[:= ]+429", re.I)),
)


def model_id(value):
    return value if isinstance(value, str) and re.fullmatch(_VALUE, value) else ""


def field(text, *names):
    pattern = r'(?<![\w.])(?:' + "|".join(map(re.escape, names)) + r')"?\s*[:=]\s*(?:Some\()?"?(' + _VALUE + r')'
    match = re.search(pattern, text)
    return match[1] if match else ""


def error_kind(text):
    return next((kind for kind, pattern in _ERRORS if pattern.search(text)), "")


def instruction_model(text):
    for block in re.findall(r"<model_instructions>(.*?)</model_instructions>", text, re.S | re.I):
        explicit = field(block, "model", "model_id")
        if explicit:
            return explicit.rstrip(".")
        # A generic family declaration such as "based on GPT-6.2" isn't a model ID.
        match = re.search(r"\b(?:gpt-\d+(?:\.\d+)?-[a-z0-9]+(?:-[a-z0-9]+)*|"
                          r"o[134]-[a-z0-9-]+|deepseek-[a-z0-9-]+)\b", block, re.I)
        if match:
            return match[0]
    return ""


def _connect(path):
    uri = path.absolute().as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri.removeprefix("file://")
    db = sqlite3.connect(uri + "?mode=ro", uri=True, timeout=.2)
    deadline = time.monotonic() + .35
    db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
    return db


@lru_cache(maxsize=8)
def _recent_outcomes(path, bucket, _stamps):
    try:
        with closing(_connect(path)) as db:
            rows = db.execute("""SELECT ts, substr(feedback_log_body,1,8192), target, level FROM logs
                WHERE ts >= ? AND ts <= ? AND
                (target LIKE '%responses_retry%' OR level IN ('WARN','ERROR'))
                ORDER BY ts DESC, ts_nanos DESC, id DESC LIMIT ?""",
                (bucket * 5 - WINDOW, bucket * 5 + 4, MAX_ROWS + 1)).fetchall()
        observations = [(ts, field(body, "model"), error_kind(body),
                         "responses_retry" in (target or "") and
                         (str(level).upper() in ("WARN", "ERROR") or _RECONNECT.search(body) is not None
                          or re.search(r"timed? out|timeout", body, re.I) is not None))
                        for ts, body, target, level in rows[:MAX_ROWS] if body]
        return observations, "partial" if len(rows) > MAX_ROWS else "recorded"
    except (OSError, sqlite3.Error):
        return (), "missing"


def capacity(path, model, now):
    # A manual reread in the same time bucket must see newly committed log rows.
    stamps = signature(path), signature(path.with_name(path.name + "-wal"))
    outcomes, source = _recent_outcomes(path, int(now) // 5, stamps)
    counts = dict(capacity=0, quota=0, rate_limit=0, retries_15m=0)
    latest = 0
    for stamp, recorded, kind, retry in outcomes:
        if not now - WINDOW <= stamp <= now:
            continue
        # Account-wide, explicitly identified quota errors can lack a model.
        same_model = recorded and recorded.casefold() == model.casefold()
        if same_model and retry:
            counts["retries_15m"] += 1
            latest = max(latest, stamp)
        if kind and (same_model or (not recorded and kind == "quota")):
            counts[kind] += 1
            latest = max(latest, stamp)
    status = next((key for key in ("quota", "capacity", "rate_limit") if counts[key]), "")
    if not status and counts["retries_15m"] >= 3:
        status = "congested"
    return {"status": status or ("clear" if source == "recorded" and model else source if source != "recorded" else "missing"),
            **counts, "checked_at": int(now), "last_error_at": latest or None,
            "window_seconds": WINDOW, "source": source}


def sampling_evidence(path, session_id, turn_id, now):
    if not session_id or not turn_id:
        return {}
    try:
        with closing(_connect(path)) as db:
            rows = db.execute("""SELECT ts, substr(feedback_log_body,1,8192) FROM logs
                WHERE thread_id = ? AND ts >= ? AND ts <= ?
                    AND instr(feedback_log_body,'run_sampling_request') > 0
                ORDER BY ts DESC, ts_nanos DESC, id DESC LIMIT 512""",
                (session_id, int(now) - 86400, int(now))).fetchall()
    except (OSError, sqlite3.Error):
        return {}
    for stamp, body in rows:
        if field(body, "turn_id", "turn.id") != turn_id:
            continue
        request = body.partition("stream_request")[2]
        model = field(request, "model") or field(body, "model")
        if model:
            return {"model": model, "timestamp": stamp,
                    "reasoning_effort": field(request, "effort", "reasoning_effort") or
                    field(body, "codex.turn.reasoning_effort", "reasoning_effort", "effort"),
                    "service_tier": field(request, "service_tier") or field(body, "service_tier")}
    return {}


_LOCAL_CONFIG_LOCK = threading.Lock()
_LOCAL_CONFIG_CACHE = {"key": None, "data": {}}


def local_config():
    path = codex_home() / "config.toml"
    try:
        stamp = path.stat()
        key = (str(path), stamp.st_mtime_ns, stamp.st_size)
    except OSError:
        return {}
    with _LOCAL_CONFIG_LOCK:
        if _LOCAL_CONFIG_CACHE["key"] == key:
            return _LOCAL_CONFIG_CACHE["data"]
    try:
        with path.open("rb") as source:
            data = tomllib.load(source)
    except (OSError, ValueError):
        return {}
    with _LOCAL_CONFIG_LOCK:
        _LOCAL_CONFIG_CACHE["key"] = key
        _LOCAL_CONFIG_CACHE["data"] = data
    return data


def tier(value):
    return {"priority": "fast", "fast": "fast", "default": "standard",
            "standard": "standard", "normal": "standard"}.get(value, "")


def fingerprint(turn, sampling, model, effort="", expected_tier=""):
    target = {"model": model, "reasoning_effort": effort, "service_tier": expected_tier}
    context = turn.get("model_context", {})
    instructions = turn.get("model_instructions", {})
    evidence = {"sampling": sampling, "context": context, "instructions": instructions}
    mismatches = []
    compared = []
    for key in target:
        normalize = tier if key == "service_tier" else str.casefold
        values = {normalize(row[key]) for row in evidence.values() if row.get(key)}
        expected = normalize(target[key])
        values.discard("")
        if values and (expected or len(values) > 1):
            compared.append(key)
        if len(values) > 1 or expected and values - {expected}:
            mismatches.append(key)
    # Requests and context report runtime metadata. Instruction text is a declaration.
    agreement = bool(model and sampling.get("model") and context.get("model"))
    actual = sampling.get("model") or context.get("model") or ""
    return {"status": "mismatch" if mismatches else "match" if agreement else "missing",
            "model": actual, "target": target, "evidence": evidence, "mismatches": mismatches,
            "compared": compared,
            "reasoning_effort": sampling.get("reasoning_effort") or context.get("reasoning_effort") or "",
            "service_tier": tier(sampling.get("service_tier") or context.get("service_tier"))}


def snapshot(turn, session_id, turn_id, model, effort="", expected_tier=""):
    path = codex_home() / "logs_2.sqlite"
    now = time.time()
    sample = sampling_evidence(path, session_id, turn_id, now) if turn else {}
    target = model or model_id(local_config().get("model"))
    identity = fingerprint(turn, sample, target, effort, expected_tier)
    status_model = target or identity["model"]
    behavior = _stored_profile(model_fingerprint.load(_fingerprint_path()), status_model, expected_tier or identity["service_tier"])
    return {"model": status_model, "capacity": capacity(path, status_model, now), "fingerprint": identity,
            "behavior": behavior.get("last_fingerprint"), "automatic": behavior.get("last_auto")}


def _stream_probe(args, *, cwd, env, timeout):
    """Drain both pipes while tracking the first upstream event and terminal turn."""
    started = time.monotonic()
    first_event = finished = None
    stdout = deque(maxlen=2048)
    errors = [set(), set()]
    retries = [0, 0]
    numbered = set()

    def record_error(line, channel):
        kind = error_kind(line)
        if kind:
            errors[channel].add(kind)
        match = _RETRY_NUMBER.search(line)
        if match:
            numbered.add(int(match[1]))
        elif _RECONNECT.search(line):
            retries[channel] += 1

    def read_stdout(stream):
        nonlocal first_event, finished
        for line in iter(stream.readline, b""):
            try:
                event = json.loads(line)
            except (UnicodeError, ValueError):
                continue
            if not isinstance(event, dict):
                continue
            event_type = event.get("type", "")
            if finished is None and isinstance(event_type, str):
                # turn.started is emitted locally before the provider answers.
                item = event.get("item")
                content = event_type.startswith("item.") and isinstance(item, dict) and item.get("type") in (
                    "agent_message", "reasoning", "reasoning_summary")
                if first_event is None and (content or event_type.startswith("response.")
                                            or event_type in ("turn.completed", "turn.failed")):
                    first_event = time.monotonic()
                if event_type in ("error", "turn.failed"):
                    record_error(line.decode("utf-8", "replace"), 0)
                if event_type == "turn.completed":
                    finished = time.monotonic()
            if len(line) <= 8192:
                stdout.append(line)

    def read_stderr(stream):
        for line in iter(stream.readline, b""):
            # Some CLI builds flush diagnostics after emitting turn.completed.
            # Only count late stderr if it identifies a reconnect attempt.
            if finished is None or _RETRY_NUMBER.search(line.decode("utf-8", "replace")):
                record_error(line.decode("utf-8", "replace"), 1)

    child = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, start_new_session=os.name != "nt",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    readers = [threading.Thread(target=read, args=(stream,), daemon=True)
               for read, stream in ((read_stdout, child.stdout), (read_stderr, child.stderr))]
    timed_out = False
    try:
        for reader in readers:
            reader.start()
        child.wait(timeout=max(.01, timeout - (time.monotonic() - started)))
        # A descendant can inherit a pipe after the CLI exits.
        deadline = started + timeout
        for reader in readers:
            reader.join(max(0, deadline - time.monotonic()))
        timed_out = any(reader.is_alive() for reader in readers)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if child.poll() is None or any(reader.is_alive() for reader in readers):
            if os.name == "nt":
                # The wrapper's Job Object closes on exit and terminates its descendants.
                if child.poll() is None:
                    taskkill_tree(child.pid, timeout=2)
                    if child.poll() is None:
                        child.kill()
            else:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        for reader in readers:
            reader.join(1)
        for reader, stream in zip(readers, (child.stdout, child.stderr)):
            if not reader.is_alive():
                stream.close()
    flags = errors[0] | errors[1]
    hard_error = next((kind for kind, _ in _ERRORS if kind in flags), "")
    status = "available" if finished is not None else hard_error or ("timeout" if timed_out else "unavailable")
    return {"status": status, "latency_ms": round(((finished or time.monotonic()) - started) * 1000),
            "ttft_ms": round((first_event - started) * 1000) if first_event is not None else None,
            "stream_retries": len(numbered) + max(retries)}, b"".join(stdout)


def _isolated_config(config):
    # Carry provider routing only. Hooks, plugins, rules, and workspace settings
    # from the user's regular Codex home have no place in this request.
    settings = {
        "model_provider": config.get("model_provider", "openai"),
        "openai_base_url": config.get("openai_base_url"),
        "chatgpt_base_url": config.get("chatgpt_base_url"),
        "cli_auth_credentials_store": "file",
    }
    lines = [f"{key} = {json.dumps(value)}" for key, value in settings.items() if isinstance(value, str)]
    provider = settings["model_provider"]
    if isinstance(provider, str) and provider != "openai":
        providers = config.get("model_providers")
        custom = providers.get(provider) if isinstance(providers, dict) else None
        if not isinstance(custom, dict):
            raise ValueError("Unknown model provider")
        lines.append("[model_providers." + json.dumps(provider) + "]")
        for key in ("name", "base_url", "env_key", "wire_api", "requires_openai_auth", "supports_websockets"):
            value = custom.get(key)
            if isinstance(value, (str, bool)):
                lines.append(f"{key} = {json.dumps(value)}")
        lines += ["request_max_retries = 0", "stream_max_retries = 0"]
    return "\n".join(lines) + "\n"


def _fingerprint_path():
    return codex_home() / "monitor-model-fingerprints.json"


def _profile(service_tier, config):
    provider = config.get("model_provider", "openai")
    providers = config.get("model_providers", {})
    custom = providers.get(provider, {}) if isinstance(providers, dict) and isinstance(provider, str) else {}
    custom_url = custom.get("base_url") if isinstance(custom, dict) else None
    scope = [provider, custom_url, config.get("openai_base_url"), config.get("chatgpt_base_url")]
    digest = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()[:16]
    return f"{tier(service_tier) or 'standard'}:{digest}"


def _stored_profile(document, model, service_tier):
    return document["models"].get(model, {}).get(_profile(service_tier, local_config()), {})


def quota_protection(limits):
    """Require both fresh rolling windows before an automatic request can spend tokens."""
    if not isinstance(limits, dict):
        return "quota_unknown"
    if limits.get("rate_limit_reached") or limits.get("spend_control_reached"):
        return "protected"
    credits = limits.get("credits")
    if (isinstance(credits, dict) and not (limits.get("primary") or limits.get("secondary"))
            and credits.get("has_credits") is False and not credits.get("unlimited")):
        return "protected"
    windows = {window.get("window_minutes"): window.get("used_percent")
               for window in (limits.get("primary"), limits.get("secondary")) if isinstance(window, dict)}
    used = [windows.get(minutes) for minutes in (300, 10080)]
    if any(type(value) in (int, float) and value >= 85 for value in used):
        return "protected"
    if any(type(value) not in (int, float) or not 0 <= value < 85 for value in used):
        return "quota_unknown"
    return ""


def _probe_observation(stdout):
    text, usage = "", {}
    for line in (stdout or b"").splitlines():
        try:
            event = json.loads(line)
        except (UnicodeError, ValueError):
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item")
        if event.get("type") == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message":
            text = item.get("text") if isinstance(item.get("text"), str) else ""
        if event.get("type") == "turn.completed":
            usage = event.get("usage")
    return model_fingerprint.extract(text, usage)


def probe(model, service_tier="", *, kind="", automatic="", mode="quick", reasoning_effort=""):
    if mode not in ("quick", "stress") or reasoning_effort not in ("", *PROBE_EFFORTS):
        raise ValueError("Invalid probe mode or reasoning effort")
    if mode == "stress" and (kind or automatic):
        raise ValueError("Stress mode is only available for manual capacity checks")
    if kind not in ("", "fingerprint") or automatic not in ("", "600", "1800") or automatic and kind != "fingerprint":
        raise ValueError("Invalid model check")
    config = local_config()
    model = model_id(model) or model_id(config.get("model"))
    effort = "low"
    if mode == "stress":
        default = config.get("model_reasoning_effort")
        effort = reasoning_effort or (default if default in PROBE_EFFORTS else "medium")
    if not _PROBE.acquire(blocking=False):
        return {"status": "busy", "model": model}
    try:
        path = _fingerprint_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with dispatch_log.locked(path.with_suffix(".lock"), wait=False):
            if not kind:
                document = model_fingerprint.load(path)
                profile = document["models"].setdefault(model, {}).setdefault(_profile(service_tier, config), {})
                result = _check_capacity(model, service_tier, config, mode, effort, profile)
                if result["status"] == "quota":
                    document["quota_failure_at"] = int(time.time())
                if model or result["status"] == "quota":
                    model_fingerprint.save(path, document)
                return result
            return _check_fingerprint(path, model, service_tier, config, automatic)
    except OSError:
        return {"status": "busy", "model": model}
    finally:
        _PROBE.release()


def _classify_capacity(result, profile, *, history_key, threshold_ms, retries_15m, succeeded):
    history = profile.setdefault("capacity_history", {})
    recent = history.get(history_key, [])
    baseline = median(recent) if recent else None
    result.update(retries_15m=retries_15m, baseline_median_ms=baseline)
    if succeeded:
        latency = result["latency_ms"]
        if (result.get("stream_retries", 0) > 0 or retries_15m >= 3
                or (len(recent) >= 3 and latency >= max(threshold_ms, baseline * 2.2))):
            result["status"] = "congested"
        history[history_key] = [*recent, latency][-12:]
    return result


def _check_capacity(model, service_tier, config, mode, effort, profile):
    stress = mode == "stress"
    if stress and not model:
        return {"status": "unknown_model", "model": "", "mode": mode, "reasoning_effort": effort}
    prompts = STRESS_PROMPTS if stress else ("Reply with OK only.",)
    deadline = time.monotonic() + (STRESS_TIMEOUT if stress else PROBE_TIMEOUT)
    samples = []
    for index, prompt in enumerate(prompts):
        if stress:
            time_left = deadline - time.monotonic()
            if time_left <= 0:
                samples.append({"status": "timeout", "latency_ms": 0})
                break
            budget = time_left / (len(prompts) - index)
            sample, _ = _run_probe(model, service_tier, config, prompt, effort=effort, timeout=budget)
        else:
            sample, _ = _run_probe(model, service_tier, config, prompt)
        samples.append(sample)
        if sample["status"] != "available":
            break

    successful = [sample["latency_ms"] for sample in samples if sample["status"] == "available"]
    timings = [sample["ttft_ms"] for sample in samples if sample.get("ttft_ms") is not None]
    last = samples[-1]["status"]
    # Explicit provider limits remain distinguishable even after a successful turn.
    status = "congested" if successful and last in ("timeout", "unavailable") else last
    result = {"status": status, "model": model, "mode": mode, "reasoning_effort": effort,
              "latency_ms": sum(sample.get("latency_ms", 0) for sample in samples),
              "ttft_ms": timings[0] if timings else None,
              "stream_retries": sum(sample.get("stream_retries", 0) for sample in samples)}
    if stress:
        result.update(samples=samples, succeeded=len(successful),
                      p50_ms=median(successful) if successful else None, max_ms=max(successful, default=None))
    retry_count = capacity(codex_home() / "logs_2.sqlite", model, time.time())["retries_15m"]
    return _classify_capacity(result, profile, history_key=f"stress:{effort}" if stress else "quick",
                              threshold_ms=18000 if stress else 12000, retries_15m=retry_count,
                              succeeded=len(successful) == len(prompts))


def _check_fingerprint(path, model, service_tier, config, automatic):
    if not model:
        return {"status": "unknown_model", "model": ""}
    document = model_fingerprint.load(path)
    model_profiles = document["models"].setdefault(model, {})
    profile = model_profiles.setdefault(_profile(service_tier, config), {})
    now = int(time.time())
    if automatic:
        # A shared timestamp prevents multiple panels from stacking paid probes.
        last = document.get("last_automatic", 0)
        if now < last + int(automatic):
            return {"status": "scheduled", "model": model, "automatic": profile.get("last_auto"),
                    "retry_at": last + int(automatic)}
        prior = profile.get("last_auto", {})
        if prior.get("status") in ("protected", "quota_unknown") and now < prior.get("checked_at", 0) + 45:
            return prior
        if (now - document.get("quota_failure_at", 0) <= WINDOW
                or capacity(path.parent / "logs_2.sqlite", model, now)["quota"]):
            protection = "protected"
        else:
            try:
                protection = quota_protection(asyncio.run(codex_usage.fetch_live_usage(limits_only=True)))
            except (ValueError, OSError, TimeoutError):
                protection = "quota_unknown"
        if protection:
            result = {"status": protection, "model": model, "checked_at": now}
            profile["last_auto"] = result
            model_fingerprint.save(path, document)
            return result
        # Persist admission before spending. An interrupted process cannot trigger immediate retries.
        document["last_automatic"] = now
        model_fingerprint.save(path, document)
    # v2 asks for 300 random integers; allow a longer generation window than the
    # tiny capacity/fingerprint-v1 probes without changing executor settings.
    result, stdout = _run_probe(model, service_tier, config, model_fingerprint.PROMPT, timeout=75)
    result["checked_at"] = int(time.time())
    if result["status"] == "quota":
        document["quota_failure_at"] = result["checked_at"]
    if result["status"] == "available":
        reference, comparison = model_fingerprint.compare(
            profile.get("baseline", {}), _probe_observation(stdout), result["latency_ms"], result["checked_at"],
            references=model_fingerprint.load_references(), target_model=model)
        profile["baseline"] = reference
        result["comparison"] = comparison
    result.update(mode="quick", reasoning_effort="low")
    _classify_capacity(result, profile, history_key="quick:fingerprint", threshold_ms=12000,
                       retries_15m=capacity(path.parent / "logs_2.sqlite", model, time.time())["retries_15m"],
                       succeeded=result["status"] == "available")
    profile["last_fingerprint"] = result
    if automatic:
        profile["last_auto"] = result
    model_fingerprint.save(path, document)
    return result


def _run_probe(model, service_tier, config, prompt, *, effort="low", timeout=PROBE_TIMEOUT):
    started = time.monotonic()
    stdout = b""
    try:
        cli = executables.executable("codex")
        if not cli:
            return {"status": "unavailable", "model": model}, stdout
        launch = executables.codex_command(cli)
        if os.name == "nt":
            launch = [sys._base_executable, "-I", str(Path(__file__).with_name("windows_job.py")), *launch]
        args = [*launch, "exec", "--ephemeral", "--ignore-rules", "--json",
                "--skip-git-repo-check", "--sandbox", "read-only",
                "-c", f'model_reasoning_effort="{effort}"',
                "-c", "analytics.enabled=false", "-c", 'web_search="disabled"',
                "-c", 'approval_policy="never"', "-c", "mcp_servers={}",
                "--disable", "shell_tool", "--disable", "hooks", "--disable", "multi_agent_v2"]
        if model:
            args.extend(("-m", model))
        requested_tier = tier(service_tier)
        if requested_tier:
            args.extend(("-c", 'service_tier="fast"' if requested_tier == "fast" else 'service_tier="default"'))
        auth = codex_home() / "auth.json"
        with tempfile.TemporaryDirectory(prefix="monitor-model-probe-") as private:
            work = Path(private) / "work"
            work.mkdir()
            home = Path(private) / "codex"
            home.mkdir()
            (home / "config.toml").write_text(_isolated_config(config), encoding="utf-8")
            if auth.is_file():
                shutil.copyfile(auth, home / "auth.json")
            env = {**os.environ, "CODEX_HOME": str(home)}
            budget = max(.01, timeout - (time.monotonic() - started))
            result, stdout = _stream_probe([*args, prompt], cwd=work, env=env, timeout=budget)
            return {**result, "model": model}, stdout
    except (OSError, ValueError):
        return {"status": "unavailable", "model": model, "latency_ms": round((time.monotonic() - started) * 1000)}, stdout
