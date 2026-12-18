"""Behavioural model fingerprint v2: 300 random integers, distribution comparison.

The probe asks a model for one line of JSON containing exactly 300 independent
integers from 1 to 9.  Digit-frequency biases are stable per model family and
need far fewer calls than a general reasoning test, while remaining a purely
behavioural signal (it is not a cryptographic identity check).

Reference cohort is built locally for the same model + provider profile; an
optional reference-library file can additionally rank the closest known model.
"""
from collections import Counter
import json
import math
import os
from statistics import median
import tempfile

VERSION = 2
LEGACY_VERSION = 1
REFERENCE_RUNS = 2
SAMPLE_SIZE = 300
DIGITS = ("1", "2", "3", "4", "5", "6", "7", "8", "9")
PROMPT = (
    'Return only one line of JSON with key "numbers": an array of exactly 300 '
    'independently chosen random integers, each from 1 to 9. '
    'Do not include any other keys, punctuation or text.'
)
DISTRIBUTIONS = ("numbers",)
CHECKS = ("single_line_json", "valid_count")

# JSD thresholds for a 300-sample multinomial over 9 bins.  The expected JSD
# between two iid samples is small (~0.01); these thresholds leave headroom for
# API-side sampling jitter while still catching a different model family.
DRIFT_JSD = float(os.environ.get("ANTIGRAVITY_MONITOR_FINGERPRINT_DRIFT_JSD", "0.025"))
SUSPECT_JSD = float(os.environ.get("ANTIGRAVITY_MONITOR_FINGERPRINT_SUSPECT_JSD", "0.05"))


def extract(text, usage=None):
    text = str(text or "")[:65536]
    lines = len(text.strip().splitlines())
    try:
        value = json.loads(text)
    except ValueError:
        value = {}
    value = value if isinstance(value, dict) else {}
    numbers = value.get("numbers")
    count = len(numbers) if isinstance(numbers, list) else 0
    valid = (isinstance(numbers, list) and count == SAMPLE_SIZE
             and all(type(n) is int and 1 <= n <= 9 for n in numbers))
    return {
        "numbers": dict(Counter(map(str, numbers))) if valid else {},
        "count": count,
        "expected": SAMPLE_SIZE,
        "range": "1-9",
        "probe": "numbers300",
        "single_line_json": lines == 1 and set(value) == {"numbers"},
        "valid_count": bool(valid),
        "lines": lines,
        "output_chars": len(text),
        "usage": {key: usage[key] for key in ("input_tokens", "output_tokens")
                  if isinstance(usage, dict) and type(usage.get(key)) is int},
    }


def js_divergence(left, right):
    """Base-2 JSD in [0, 1] for two nonempty empirical distributions."""
    if not left or not right:
        return None
    a, b = sum(left.values()), sum(right.values())
    if not a or not b:
        return None
    score = 0.0
    for key in left.keys() | right.keys():
        p, q = left.get(key, 0) / a, right.get(key, 0) / b
        middle = (p + q) / 2
        score += sum(x * math.log2(x / middle) for x in (p, q) if x)
    return max(0.0, min(1.0, score / 2))


def _valid_baseline(baseline):
    return (isinstance(baseline, dict) and baseline.get("probe") == "numbers300"
            and baseline.get("sample_size") == SAMPLE_SIZE
            and isinstance(baseline.get("distribution"), dict)
            and bool(baseline["distribution"].get("numbers"))
            and isinstance(baseline.get("samples"), int) and baseline["samples"] > 0)


def compare(baseline, sample, latency_ms, now, *, references=None, target_model=""):
    """Build/persist a fixed reference cohort, then compare a 300-integer sample."""
    if not _valid_baseline(baseline):
        baseline = {}
    count = baseline.get("samples", 0)
    base_dist = baseline.get("distribution", {}).get("numbers", {})
    checks = baseline.get("checks", {})
    usable = bool(sample.get("numbers")) and sample.get("valid_count") is True
    sample_dist = sample.get("numbers", {})

    scores = {"numbers": js_divergence(base_dist, sample_dist) if usable and count else None}
    distance = scores["numbers"] if count and usable else None
    consistency = sum(bool(sample.get(key)) for key in CHECKS) / len(CHECKS)
    reference_consistency = (sum(checks.get(key, 0) for key in CHECKS) / (count * len(CHECKS))
                             if count else None)
    loss = max(0.0, reference_consistency - consistency) if reference_consistency is not None else 0.0

    nearest = []
    reference_distance = None
    if usable and isinstance(references, dict) and references:
        for name, distribution in references.items():
            score = js_divergence(distribution, sample_dist)
            if score is not None:
                nearest.append({"model": str(name), "jsd": round(score, 4), "similarity": round(1 - score, 4)})
        nearest.sort(key=lambda item: item["jsd"])
        for item in nearest:
            if target_model and item["model"].casefold() == target_model.casefold():
                reference_distance = next((raw["jsd"] for raw in nearest if raw["model"].casefold() == target_model.casefold()), None)
                break

    if not usable:
        status = "insufficient"
    elif count == 0:
        status = "established"
    elif count < REFERENCE_RUNS:
        status = "collecting"
    else:
        effective = distance
        if reference_distance is not None:
            effective = reference_distance if effective is None else max(effective, reference_distance)
        if effective is None:
            status = "insufficient"
        elif loss >= 0.5 and effective >= SUSPECT_JSD:
            status = "suspect"
        elif effective >= DRIFT_JSD or loss >= 0.25:
            status = "drift"
        else:
            status = "match"

    if usable and count < REFERENCE_RUNS:
        latencies = [*baseline.get("latencies_ms", []), latency_ms]
        distribution = (Counter(base_dist) + Counter(sample_dist)) if count else Counter(sample_dist)
        baseline = {
            "probe": "numbers300",
            "sample_size": SAMPLE_SIZE,
            "digits": list(DIGITS),
            "samples": count + 1,
            "distribution": {"numbers": dict(distribution)},
            "checks": {name: checks.get(name, 0) + int(bool(sample.get(name))) for name in CHECKS},
            "latencies_ms": latencies,
            "latency_median_ms": median(latencies),
            "updated_at": now,
        }
    latencies = baseline.get("latencies_ms", [])
    report = {
        "status": status,
        "probe": "numbers300",
        "sample_size": SAMPLE_SIZE,
        "sample": sample,
        "similarity": round(1 - distance, 4) if distance is not None else None,
        "jsd": round(distance, 4) if distance is not None else None,
        "jsd_by_probe": {k: round(v, 4) if v is not None else None for k, v in scores.items()},
        "distance": round(distance, 4) if distance is not None else None,
        "consistency": consistency,
        "baseline_consistency": reference_consistency,
        "baseline_samples": baseline.get("samples", 0),
        "baseline_median_ms": median(latencies) if latencies else None,
        "baseline_updated_at": baseline.get("updated_at"),
        "nearest_models": nearest[:5],
        "reference_distance": round(reference_distance, 4) if reference_distance is not None else None,
        "target_model": target_model,
        "thresholds": {"drift_jsd": DRIFT_JSD, "suspect_jsd": SUSPECT_JSD},
    }
    return baseline, report


def load_references():
    """Optional reference-distribution library: {model: {digits: count-or-frequency}}."""
    path = os.environ.get("ANTIGRAVITY_MONITOR_FINGERPRINT_REFERENCES", "").strip()
    if path:
        candidate = path
    else:
        from codex_paths import codex_home
        candidate = str(codex_home() / "monitor-model-fingerprint-references.json")
    try:
        with open(candidate, encoding="utf-8") as stream:
            document = json.load(stream)
    except (OSError, ValueError):
        return {}
    models = document.get("models", document) if isinstance(document, dict) else {}
    if not isinstance(models, dict):
        return {}
    result = {}
    for name, value in models.items():
        body = value.get("distribution", value) if isinstance(value, dict) else None
        if isinstance(body, dict) and isinstance(body.get("numbers"), dict):
            body = body["numbers"]
        if not isinstance(body, dict):
            continue
        numbers = {}
        for digit in DIGITS:
            raw = body.get(digit, body.get(int(digit), 0))
            if isinstance(raw, (int, float)) and raw > 0 and math.isfinite(raw):
                numbers[digit] = float(raw)
        if numbers:
            result[str(name)] = numbers
    return result


def _upgrade(document):
    document["version"] = VERSION
    models = document.setdefault("models", {})
    for profiles in models.values():
        if not isinstance(profiles, dict):
            continue
        for body in profiles.values():
            if not isinstance(body, dict):
                continue
            baseline = body.get("baseline")
            if baseline is not None and not _valid_baseline(baseline):
                body["legacy_baseline"] = body.pop("baseline")
            last = body.get("last_fingerprint")
            if isinstance(last, dict) and last.get("comparison", {}).get("probe") != "numbers300":
                body["legacy_fingerprint"] = body.pop("last_fingerprint")
    return document


def load(path):
    try:
        with path.open(encoding="utf8") as stream:
            document = json.loads(stream.read(2 * 1024 * 1024))
        if (isinstance(document, dict) and document.get("version") in (LEGACY_VERSION, VERSION)
                and isinstance(document.get("models"), dict)):
            if document.get("version") != VERSION:
                return _upgrade(document)
            for profiles in document["models"].values():
                if isinstance(profiles, dict):
                    for body in profiles.values():
                        if isinstance(body, dict):
                            baseline = body.get("baseline")
                            if baseline is not None and not _valid_baseline(baseline):
                                body["legacy_baseline"] = body.pop("baseline")
            return document
    except (OSError, ValueError):
        pass
    return {"version": VERSION, "models": {}}


def save(path, document):
    # Called under the shared probe lock. An interrupted write leaves the previous reference intact.
    document["version"] = VERSION
    descriptor, name = tempfile.mkstemp(prefix=".monitor-model-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf8") as stream:
            json.dump(document, stream, ensure_ascii=True, separators=(",", ":"))
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
