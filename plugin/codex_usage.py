"""Read Codex quota and token activity without opening account storage."""

import asyncio
from bisect import bisect_left
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import sqlite3
import stat
from struct import Struct
from threading import Event, Lock, Thread
import time
import zlib

import codex_paths
import executables
import model_catalog
import run_models


SCAN_INTERVAL = 0.6
HISTORY_SCAN_INTERVAL = 8
CHUNK_BYTES = 64 * 1024
HEAD_BYTES = 8 * 1024
TAIL_BYTES = 256 * 1024
FIRST_TOKEN_SCAN_BYTES = 2 * 1024 * 1024
PROBE_BYTES = 16 * 1024
MAX_BOUNDARY_PROBES = 32
FIRST_RENDER_BUDGET = 0.008
SERVER_START_MS = time.time_ns() // 1_000_000
ACCOUNT_READ_TIMEOUT = 2
MAX_COUNT = (1 << 53) - 1
_TIMESTAMP_VALUE = re.compile(rb'\s*:\s*("([^"\r\n]{1,64})"|[0-9]{1,15})')
_PERIOD_DAYS = {"today_tokens": 1, "week_tokens": 7, "half_month_tokens": 15,
                "month_tokens": 30, "half_year_tokens": 180, "year_tokens": 365}
_SAMPLE = Struct("<qQQ")
_HISTORY_CACHE = "monitor-codex-usage-v2.sqlite3"
_LEGACY_HISTORY_CACHE = "monitor-codex-usage-v1.sqlite3"
_ROLLOUT_ID = re.compile(r"[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}(?=\.jsonl$)", re.ASCII | re.I)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _field(value, *names):
    return next((value[name] for name in names if value.get(name) is not None), None)


def _count(value):
    return value if type(value) is int and 0 <= value <= MAX_COUNT else None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _label(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,79}", value):
        return value
    return None


def _boolean(value):
    return value if type(value) is bool else None


def _window(raw):
    raw = _mapping(raw)
    used = _number(_field(raw, "used_percent", "usedPercent"))
    minutes = _count(_field(raw, "window_minutes", "window_duration_mins", "windowDurationMins"))
    resets = _count(_field(raw, "resets_at", "resetsAt"))
    if used is None and not resets:
        return None
    return {
        "used_percent": min(100, max(0, used)) if used is not None else None,
        "window_minutes": minutes or None,
        "resets_at": resets if resets and resets <= 253402300799 else None,
    }


def normalize_rate_limits(raw):
    """Map rollout snake_case and app-server v2 camelCase to the same fields."""
    raw = _mapping(raw)
    primary = _window(raw.get("primary"))
    secondary = _window(raw.get("secondary"))
    if primary and primary["window_minutes"] == 7 * 24 * 60 and secondary is None:
        primary, secondary = None, primary
    raw_credits = _mapping(raw.get("credits"))
    credits = {
        "has_credits": _boolean(_field(raw_credits, "has_credits", "hasCredits")),
        "unlimited": _boolean(raw_credits.get("unlimited")),
        "balance": _number(raw_credits.get("balance")),
    }
    reached_type = _label(_field(raw, "rate_limit_reached_type", "rateLimitReachedType"))
    reached = (_field(raw, "rate_limit_reached", "rateLimitReached") is True
               or reached_type not in (None, "none", "unknown", "not_reached"))
    normalized = {
        "primary": primary,
        "secondary": secondary,
        "credits": credits if any(value is not None for value in credits.values()) else None,
        "plan_type": _label(_field(raw, "plan_type", "planType")),
        "limit_id": _label(_field(raw, "limit_id", "limitId")),
        "limit_name": _label(_field(raw, "limit_name", "limitName")),
        "rate_limit_reached_type": reached_type,
        "rate_limit_reached": reached,
        "spend_control_reached": _field(raw, "spend_control_reached", "spendControlReached") is True,
    }
    # Codex can emit a default identifier with no rate-limit information.
    return normalized if any(value for key, value in normalized.items()
                             if key not in ("limit_id", "limit_name")) else None


def token_count_context_window(payload):
    info = _mapping(_mapping(payload).get("info"))
    return _count(_field(info, "model_context_window", "modelContextWindow")) or None


def warning_level(limits):
    limits = _mapping(limits)
    percent = max((_mapping(limits.get(key)).get("used_percent") or 0)
                  for key in ("primary", "secondary"))
    credits = _mapping(limits.get("credits"))
    balance = credits.get("balance")
    credits_only_exhausted = (not limits.get("primary") and not limits.get("secondary")
                              and credits.get("unlimited") is False
                              and balance is not None and balance <= 0)
    if (limits.get("rate_limit_reached") or limits.get("spend_control_reached")
            or percent >= 95 or credits_only_exhausted):
        return "critical"
    return "warn" if percent >= 80 else "ok"


def _observed_ms(value, fallback):
    if isinstance(value, str) and len(value) <= 64:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
            return int(moment.timestamp() * 1000)
        except (ValueError, OverflowError, OSError):
            pass
    if type(value) in (int, float) and 0 < value < 253402300799000:
        return int(value if value >= 1e12 else value * 1000)
    return fallback


def _token_usage(raw):
    raw = _mapping(raw)
    total = _count(raw.get("total_tokens"))
    if total is None:
        input_tokens = _count(raw.get("input_tokens"))
        output_tokens = _count(raw.get("output_tokens"))
        if input_tokens is not None or output_tokens is not None:
            total = (input_tokens or 0) + (output_tokens or 0)
    return total, _count(raw.get("cached_input_tokens"))


def _token_record(line, fallback):
    if len(line) > CHUNK_BYTES or b'"token_count"' not in line:
        return None
    try:
        record = _mapping(json.loads(line))
    except (ValueError, RecursionError):
        return None
    payload = _mapping(record.get("payload"))
    if record.get("type") != "event_msg" or payload.get("type") != "token_count":
        return None
    info = _mapping(payload.get("info"))
    return (_observed_ms(record.get("timestamp"), fallback),
            normalize_rate_limits(payload.get("rate_limits")),
            _token_usage(info.get("total_token_usage")), _token_usage(info.get("last_token_usage")))


def _token_rows(data, offset, fallback):
    # Locate just the relevant JSONL records. Tool output can dominate the file.
    cursor = 0
    while (marker := data.find(b'"token_count"', cursor)) != -1:
        start = data.rfind(b"\n", cursor, marker) + 1 or cursor
        stop = data.find(b"\n", marker)
        stop = len(data) if stop == -1 else stop
        cursor = stop + 1
        if (start or offset == 0) and stop - start <= CHUNK_BYTES:
            row = _token_record(data[start:stop], fallback)
            if row:
                yield offset + start, row


def _event_timestamps(data, offset):
    """Read timestamp prefixes without decoding potentially large event bodies."""
    cursor = 0
    key = b'"timestamp"'
    while (marker := data.find(key, cursor)) != -1:
        start = data.rfind(b"\n", 0, marker) + 1
        cursor = marker + len(key)
        if (start or offset == 0) and marker - start <= 8 and data[start:marker].strip() == b"{":
            match = _TIMESTAMP_VALUE.match(data, cursor)
            if match:
                value = match[2].decode("ascii", errors="replace") if match[2] else int(match[1])
                stamp = _observed_ms(value, None)
                if stamp is not None:
                    yield offset + start, stamp


def _read_tail(stream, size, fallback, *, want_limits, want_usage=True):
    # Most Codex rollouts have a final token_count event within the first page.
    data, offset = b"", size
    for length in (HEAD_BYTES, 4 * HEAD_BYTES, 16 * HEAD_BYTES, TAIL_BYTES):
        start = max(0, size - length)
        stream.seek(start)
        data = stream.read(offset - start) + data
        offset = start
        rows = list(_token_rows(data, offset, fallback))
        if not offset or ((not want_usage or any(row[2][0] is not None for _, row in rows))
                          and (not want_limits or any(row[1] for _, row in rows))):
            break
    return offset, data, rows


def _prefix_token_rows(stream, head, end, fallback):
    """Continue reading the prefix, retaining at most one unfinished JSONL row."""
    position = len(head)
    # Keep the newline before the fragment so _token_rows can distinguish it
    # from a fragment whose beginning is outside the scanned bytes.
    pending = head[max(0, head.rfind(b"\n")):]
    stream.seek(position)
    while position < end:
        block = stream.read(min(CHUNK_BYTES, end - position))
        if not block:
            break
        start = position - len(pending)
        data = pending + block
        position += len(block)
        newline = data.rfind(b"\n")
        if newline >= 0:
            yield from _token_rows(data[:newline + 1], start, fallback)
            pending = data[newline:]
        else:
            pending = data
        if len(pending) > CHUNK_BYTES + 1:
            pending = b""


def _boundary_total(stream, end, boundary, fallback, head_rows, head_end, tail_offset, tail_rows):
    """Find the cumulative token count immediately before a wall-clock boundary."""
    def before(rows):
        return next(((offset, row[2]) for offset, row in reversed(rows)
                     if row[0] < boundary and row[2][0] is not None), (-1, (0, 0)))

    def after(rows):
        return next(((offset, row) for offset, row in rows
                     if row[0] >= boundary and row[2][0] is not None), (end, None))

    tail_total = before(tail_rows)
    if tail_total[0] >= 0 or not tail_offset:
        return tail_total[1], True
    best = before(head_rows)
    earliest = after(tail_rows)
    left, right = head_end, tail_offset
    probes = 0
    while right - left > PROBE_BYTES and probes < MAX_BOUNDARY_PROBES:
        middle = (left + right) // 2
        quarter = (right - left) // 4
        for center in (middle, middle - quarter, middle + quarter):
            if probes >= MAX_BOUNDARY_PROBES:
                break
            probes += 1
            start = max(left, center - PROBE_BYTES // 2)
            stream.seek(start)
            data = stream.read(min(PROBE_BYTES, right - start))
            rows = list(_token_rows(data, start, fallback))
            candidate = before(rows)
            if candidate[0] > best[0]:
                best = candidate
            candidate = after(rows)
            if candidate[0] < earliest[0]:
                earliest = candidate
            stamps = list(_event_timestamps(data, start))
            if stamps:
                break
        if not stamps:
            left = right = middle
            break
        split = next((offset for offset, stamp in stamps if stamp >= boundary), None)
        if split is None:
            left = center + 1
        elif stamps[0][1] >= boundary:
            right = center
        else:
            left = right = split
            break
    start = max(0, (left + right - TAIL_BYTES) // 2)
    stream.seek(start)
    data = stream.read(min(TAIL_BYTES, end - start))
    rows = list(_token_rows(data, start, fallback))
    _, first = after(rows)
    stamps = list(_event_timestamps(data, start))
    spans = bool(stamps and stamps[0][1] < boundary <= stamps[-1][1])
    candidate = before(rows)
    if spans and candidate[0] >= best[0] and candidate[0] >= 0:
        return candidate[1], True
    # A long tool response can separate the boundary from the previous
    # counter. When the first new-day request is in the search window, its
    # cumulative usage minus its request usage gives the earlier counter.
    if spans and first and first[3][0] is not None:
        _, _, (total, cached), (last, last_cached) = first
        if total >= last + best[1][0]:
            previous_cached = max(0, cached - last_cached) if None not in (cached, last_cached) else best[1][1]
            return (total - last, previous_cached), True
    # An oversized event or sparse gap can hide the boundary. Count the
    # confirmed in-window deltas without assigning unknown usage to this day.
    candidate = after(rows)
    if candidate[0] < earliest[0]:
        earliest = candidate
    return (earliest[1][2] if earliest[1] else best[1]), False


def _appended_lines(stream, start, end, fallback):
    stream.seek(start)
    while stream.tell() < end:
        line = stream.readline(min(CHUNK_BYTES + 1, end - stream.tell()))
        if not line:
            break
        if not line.endswith(b"\n") and stream.tell() == end and not _token_record(line, fallback):
            break  # Retry a partially written row on the next append.
        if len(line) <= CHUNK_BYTES:
            yield stream.tell(), line
        else:
            while not line.endswith(b"\n") and stream.tell() < end:
                line = stream.readline(min(CHUNK_BYTES + 1, end - stream.tell()))
                if not line:
                    return
            if line.endswith(b"\n"):
                yield stream.tell(), b""


def _midnight(day):
    return int(datetime.combine(day, datetime.min.time()).timestamp() * 1000)


@dataclass(frozen=True)
class _UsageWindow:
    today: date
    starts: tuple
    end: int
    server_start: int

    @property
    def cutoff(self):
        return self.starts[1]

    @classmethod
    def current(cls, server_start):
        today = date.today()
        starts = tuple(_midnight(today - timedelta(days=days - 1)) for days in _PERIOD_DAYS.values())
        return cls(today, starts, _midnight(today + timedelta(days=1)), server_start)


def _empty_usage():
    return dict.fromkeys((*_PERIOD_DAYS, "since_mcp_start_tokens", "all_time_tokens",
                          "today_cached", "today_sessions"), 0)


@dataclass
class _Counter:
    total: tuple = (None, None)
    pending: int = 0
    pending_cached: int = 0

    def delta(self, total, last):
        previous, previous_cached = self.total
        tokens, cached = total
        last_tokens, last_cached = last
        if tokens is None:
            self.pending += last_tokens or 0
            self.pending_cached += last_cached or 0
            return last_tokens or 0, last_cached or 0
        self.total = total
        if previous is None and last_tokens is not None and tokens > last_tokens + self.pending:
            # A fork can start with a cumulative counter inherited from its parent.
            change = last_tokens
            cached_change = last_cached if last_cached is not None else min(last_tokens, cached or 0)
        elif previous is None or tokens >= previous:
            # Cumulative counters can repeat on a rate-limit-only event.
            change = max(0, tokens - (previous or 0) - self.pending)
            cached_change = (max(0, cached - (previous_cached or 0) - self.pending_cached)
                             if cached is not None else last_cached or 0)
        else:
            change = last_tokens if last_tokens is not None else tokens
            cached_change = last_cached if last_cached is not None else cached or 0
        self.pending = self.pending_cached = 0
        return change, cached_change


@dataclass
class _Rollout:
    stamp: tuple
    identity: tuple
    window: _UsageWindow
    end: int = 0
    anchor: bytes = b""
    counter: _Counter = field(default_factory=_Counter)
    usage: dict = field(default_factory=_empty_usage)
    usage_partial: bool = False
    observed_ms: int = 0
    limits: dict | None = None

    def note_limits(self, observed, limits):
        if limits and (self.limits is None or observed >= self.observed_ms):
            self.limits, self.observed_ms = limits, observed

    def note_row(self, observed, limits, total, last):
        self.note_limits(observed, limits)
        tokens, cached = self.counter.delta(total, last)
        if not tokens:
            return
        self.usage["all_time_tokens"] += tokens
        if observed >= self.window.server_start:
            self.usage["since_mcp_start_tokens"] += tokens
        if observed < self.window.end:
            for name, boundary in zip(_PERIOD_DAYS, self.window.starts):
                if observed >= boundary:
                    self.usage[name] += tokens
            if observed >= self.window.starts[0]:
                self.usage["today_cached"] += min(tokens, cached)


def _sample_end(tail, offset, end, fallback):
    if tail.endswith(b"\n"):
        return end
    last_break = tail.rfind(b"\n")
    last_row = tail[last_break + 1:]
    return end if _token_record(last_row, fallback) else offset + last_break + 1


def _initialize_rollout(stream, entry, end, fallback, window, want_limits):
    stream.seek(0)
    head = stream.read(min(HEAD_BYTES, end))
    head_time = next((stamp for _, stamp in _event_timestamps(head, 0)), None)
    if len(head) == end:
        offset, tail, rows = 0, head, list(_token_rows(head, 0, fallback))
    else:
        offset, tail, rows = _read_tail(stream, end, fallback, want_limits=want_limits)
        if 0 < offset <= len(head):
            offset, tail = 0, head[:offset] + tail
            rows = list(_token_rows(tail, 0, fallback))
    if offset:
        head_rows = list(_token_rows(head, 0, fallback))
        first = next(((position, row) for position, row in head_rows if row[2][0] is not None), None)
        prefix_end = min(offset, FIRST_TOKEN_SCAN_BYTES)
        if first is None and len(head) < prefix_end:
            for position, row in _prefix_token_rows(stream, head, prefix_end, fallback):
                if head_rows and position <= head_rows[-1][0]:
                    continue  # A complete row may already end at the head read.
                head_rows.append((position, row))
                if row[2][0] is not None:
                    first = position, row
                    break

        baseline = 0, 0
        first_observed = None
        head_end = max(0, head.rfind(b"\n"))
        if first is not None:
            first_pos, first_row = first
            first_observed, _, (first_tokens, first_cached), (first_last, first_last_cached) = first_row
            head_end = max(head_end, first_pos)
            if first_last is not None and first_tokens > first_last:
                prior_cached = first_last_cached if first_last_cached is not None else min(first_last, first_cached or 0)
                baseline = first_tokens - first_last, max(0, (first_cached or 0) - prior_cached)
            # Last-only rows before the first cumulative value require exact
            # accounting because their usage can precede a window boundary.
            entry.usage_partial = any(any(row[3]) for position, row in head_rows if position < first_pos)
        else:
            entry.usage_partial = True
        if first_observed is None:
            first_observed = head_time

        counters = [row[2][0] for _, row in head_rows if row[2][0] is not None]
        counters.extend(row[2][0] for _, row in rows if row[2][0] is not None)
        if any(previous > current for previous, current in zip(counters, counters[1:])):
            # A reset invalidates the cumulative shortcut across the skipped
            # middle of the file. Reconcile it on the exact scan worker.
            entry.usage_partial = True
        for _, row in rows:
            entry.note_limits(row[0], row[1])
        final = next(((index, row) for index, (_, row) in reversed(list(enumerate(rows)))
                      if row[2][0] is not None), None)
        if final:
            index, (observed, _, total, _) = final
            entry.counter.total = total
            totals = {}

            def before(boundary):
                if boundary > observed:
                    return total
                if first_observed is not None and boundary <= first_observed:
                    return baseline
                if boundary not in totals:
                    prior, exact = _boundary_total(stream, end, boundary, fallback, head_rows, head_end, offset, rows)
                    totals[boundary] = prior
                    entry.usage_partial |= not exact
                return totals[boundary]

            dated_total, dated_cached = before(window.end)
            for name, boundary in zip(_PERIOD_DAYS, window.starts):
                previous, previous_cached = before(boundary)
                entry.usage[name] = max(0, dated_total - previous)
                if name == "today_tokens":
                    entry.usage["today_cached"] = min(entry.usage[name],
                        max(0, (dated_cached or 0) - (previous_cached or 0)))
            entry.usage["all_time_tokens"] = max(0, total[0] - baseline[0])
            entry.usage["since_mcp_start_tokens"] = max(0, total[0] - before(window.server_start)[0])
            rows = rows[index + 1:]
        else:
            entry.usage_partial = True

    for _, row in rows:
        entry.note_row(*row)
    entry.end = _sample_end(tail, offset, end, fallback)


def _read_rollout(path, stamp, previous, window, want_limits):
    fallback = stamp[0] // 1_000_000
    with open(path, "rb") as stream:
        actual = os.fstat(stream.fileno())
        identity = actual.st_dev, actual.st_ino
        end = min(stamp[1], actual.st_size)
        appended = False
        if (previous and previous.window == window and previous.identity == identity
                and previous.stamp[1] < stamp[1] and 0 <= end - previous.end <= TAIL_BYTES):
            stream.seek(previous.end - len(previous.anchor))
            appended = stream.read(len(previous.anchor)) == previous.anchor
        if appended:
            entry = previous
            entry.stamp = stamp
            for line_end, line in _appended_lines(stream, entry.end, end, fallback):
                entry.end = line_end
                if row := _token_record(line, fallback):
                    entry.note_row(*row)
        else:
            entry = _Rollout(stamp, identity, window)
            _initialize_rollout(stream, entry, end, fallback, window, want_limits)
        stream.seek(max(0, entry.end - 128))
        entry.anchor = stream.read(min(entry.end, 128))
        return entry


@dataclass
class _Summary:
    head_time: int | None
    observed: int
    total: int
    cached: int
    observed_ms: int
    limits: dict | None
    checkpoints: list
    details: bytes | None
    cache_key: tuple | None = None
    window: _UsageWindow | None = None
    usage: dict = field(default_factory=dict)
    usage_partial: bool = False

    def _before(self, boundary):
        if boundary > self.observed:
            return self.total, self.cached
        day = bisect_left(self.checkpoints, boundary, key=lambda row: row[0]) - 1
        if day < 0:
            return 0, 0
        _, last, total, cached = self.checkpoints[day]
        if last < boundary:
            return total, cached
        # Calendar windows use the sparse daily index. An intra-day start
        # needs the exact token timestamps, even if this comes from disk cache.
        previous = tuple(self.checkpoints[day - 1][2:]) if day else (0, 0)
        details = self.details if self.details is not None else _load_details(*self.cache_key)
        for stamp, total, cached in _SAMPLE.iter_unpack(zlib.decompress(details)):
            if stamp >= boundary:
                break
            previous = total, cached
        return previous

    def for_window(self, window):
        if self.window != window:
            dated_total, dated_cached = self._before(window.end)
            usage = _empty_usage()
            for name, boundary in zip(_PERIOD_DAYS, window.starts):
                previous, cached = self._before(boundary)
                usage[name] = dated_total - previous
                if name == "today_tokens":
                    usage["today_cached"] = dated_cached - cached
            usage["all_time_tokens"] = self.total
            usage["since_mcp_start_tokens"] = self.total - self._before(window.server_start)[0]
            self.usage, self.window = usage, window
        return self

    def metadata(self):
        return json.dumps((self.head_time, self.observed, self.total, self.cached,
                           self.observed_ms, self.limits, self.checkpoints), separators=(",", ":"))


def _history_lines(stream, stop):
    while not stop.is_set() and (line := stream.readline(CHUNK_BYTES + 1)):
        if len(line) <= CHUNK_BYTES:
            yield line
        else:
            # Discard oversized tool events without holding an entire line.
            yield line[:HEAD_BYTES]
            while not line.endswith(b"\n") and not stop.is_set():
                line = stream.readline(CHUNK_BYTES + 1)
                if not line:
                    return


def _read_summary(path, stamp, stop):
    opener = run_models.zstd.open if path.endswith(".zst") else open
    fallback = stamp[0] // 1_000_000
    first = last = b""
    events = []
    unknown_time = []
    observed_ms, limits = 0, None
    counter = _Counter()
    with opener(path, "rb") as stream:
        for line in _history_lines(stream, stop):
            if not first:
                first = line
            if line not in (b"\n", b"\r\n"):
                last = line
            if row := _token_record(line, None):
                observed, row_limits, total, recent = row
                tokens, cached = counter.delta(total, recent)
                if tokens or row_limits:
                    if observed is None:
                        unknown_time.append((tokens, min(tokens, cached), row_limits))
                    else:
                        if tokens:
                            events.append((observed, tokens, min(tokens, cached)))
                        if row_limits and observed >= observed_ms:
                            observed_ms, limits = observed, row_limits
    if stop.is_set() or _file_stamp(os.stat(path, follow_symlinks=False)) != stamp:
        return None
    head_time = next((ts for _, ts in _event_timestamps(first[:HEAD_BYTES], 0)), None)
    last_time = next((ts for _, ts in _event_timestamps(last[:HEAD_BYTES], 0)), fallback)
    for tokens, cached, row_limits in unknown_time:
        if tokens:
            events.append((last_time, tokens, cached))
        if row_limits and last_time >= observed_ms:
            observed_ms, limits = last_time, row_limits

    total = cached = 0
    earliest = latest = next_day = None
    checkpoints = []
    details = bytearray()
    encoder = zlib.compressobj(level=1)
    # Most rollouts already have chronological events. Sort the token
    # samples alone so late timestamps still land in the right local day.
    events.sort(key=lambda row: row[0])
    for observed, tokens, cached_tokens in events:
        if next_day is None or observed >= next_day:
            if latest is not None:
                checkpoints.append((earliest, latest, total, cached))
            earliest = observed
            day = datetime.fromtimestamp(observed / 1000).date()
            next_day = _midnight(day + timedelta(days=1))
        total += tokens
        cached += cached_tokens
        latest = observed
        details.extend(encoder.compress(_SAMPLE.pack(observed, total, cached)))
    if latest is not None:
        checkpoints.append((earliest, latest, total, cached))
    details.extend(encoder.flush())
    return _Summary(head_time, latest if latest is not None else last_time, total, cached,
                    observed_ms, limits, checkpoints, bytes(details))


def _read_history_db(path):
    return closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.02))


def _remove_legacy_history(path):
    if path.name == _HISTORY_CACHE:
        try:
            path.with_name(_LEGACY_HISTORY_CACHE).unlink()
        except OSError:
            pass


def _load_history(path):
    _remove_legacy_history(path)
    summaries = {}
    try:
        with _read_history_db(path) as db:
            for name, mtime, size, metadata in db.execute("SELECT path, mtime, size, metadata FROM rollouts"):
                try:
                    summary = _Summary(*json.loads(metadata), details=None, cache_key=(path, name, mtime, size))
                except (ValueError, TypeError, RecursionError):
                    continue
                summaries[name] = (mtime, size), summary
    except (OSError, sqlite3.Error):
        pass
    return summaries


def _load_details(path, name, mtime, size):
    with _read_history_db(path) as db:
        row = db.execute("SELECT details FROM rollouts WHERE path = ? AND mtime = ? AND size = ?",
                         (name, mtime, size)).fetchone()
    if row is None:
        raise ValueError("Missing rollout checkpoints")
    return row[0]


def _open_history(path):
    _remove_legacy_history(path)
    db = None
    try:
        db = sqlite3.connect(path, timeout=0.02)
        db.execute("CREATE TABLE IF NOT EXISTS rollouts "
                   "(path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER, metadata TEXT, details BLOB)")
        return db
    except (OSError, sqlite3.Error):
        if db is not None:
            db.close()
        return None


def _file_stamp(info):
    if (stat.S_ISREG(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return info.st_mtime_ns, info.st_size
    return None


def _rollout_files(root, recent_dirs=None):
    directories = [root]
    seen = {os.path.normcase(os.path.realpath(root))}
    is_junction = getattr(os.path, "isjunction", lambda _: False) if os.name == "nt" else (lambda _: False)
    while directories:
        directory = directories.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if recent_dirs is not None and entry.path not in recent_dirs:
                                continue
                            info = entry.stat(follow_symlinks=False)
                            reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                            if not reparse:
                                directories.append(entry.path)
                            elif is_junction(entry.path):
                                target = os.path.normcase(os.path.realpath(entry.path))
                                if target not in seen:
                                    seen.add(target)
                                    directories.append(entry.path)
                        elif entry.name.startswith("rollout-") and entry.name.endswith((".jsonl", ".jsonl.zst")):
                            stamp = _file_stamp(entry.stat(follow_symlinks=False))
                            if stamp:
                                yield entry.path, stamp
                    except OSError:
                        continue
        except OSError:
            continue


class _Scan:
    def __init__(self, root, stop, start_override):
        self.root = root
        self.roots = (root, root.with_name("archived_sessions")) if root.name == "sessions" else (root,)
        self.stop = stop
        self.start_override = start_override
        self.lock = Lock()
        self.pending = False
        self.last_read = 0
        self.next_history_scan = 0
        self.files = {}
        self.rollouts = {}
        self.sessions = {}
        self.cache_file = root.parent / _HISTORY_CACHE
        self.history = None
        self.history_worker = None
        self.repair_worker = None
        self.history_results = SimpleQueue()
        self.failed = {}
        self.result = (None, None, _empty_usage())
        self.live = (0, None, None)

    def _recent_dirs(self, today):
        branches = {self.root}
        for folder in self._recent_days(today):
            branches.update((folder, folder.parent, folder.parent.parent))
        return {str(directory) for directory in branches}

    def _recent_days(self, today):
        return tuple(self.root / day.strftime("%Y/%m/%d") for day in (today, today - timedelta(days=1)))

    def _peek_limits(self):
        # The first paint can use a recent quota before history totals are ready.
        deadline = time.monotonic() + FIRST_RENDER_BUDGET
        candidates = []
        # Go directly to the dated directories, leaving time for the tail read.
        inventory_deadline = deadline - FIRST_RENDER_BUDGET / 2
        for directory in (*self._recent_days(date.today()), self.root):
            for candidate in _rollout_files(directory, ()):
                if not candidate[0].endswith(".zst"):
                    candidates.append(candidate)
                if time.monotonic() >= inventory_deadline:
                    break
            if candidates and time.monotonic() >= inventory_deadline:
                break
        latest, limits = None, None
        for index, (path, (mtime, size)) in enumerate(sorted(candidates, key=lambda row: row[1][0], reverse=True)):
            if latest is not None and mtime // 1_000_000 < latest:
                break
            # Always try one bounded tail read, even on a slow directory listing.
            if index and time.monotonic() >= deadline:
                break
            try:
                with open(path, "rb") as stream:
                    _, _, rows = _read_tail(stream, size, mtime // 1_000_000, want_limits=True, want_usage=False)
            except OSError:
                continue
            for _, (observed, row_limits, _, _) in reversed(rows):
                if row_limits and (latest is None or observed > latest):
                    latest, limits = observed, row_limits
        if limits:
            self.result = latest, limits, self.result[2]

    def _candidates(self, today):
        now = time.monotonic()
        if now >= self.next_history_scan:
            self._inventory(now)
        else:
            recent_dirs = self._recent_dirs(today)
            recent = dict(_rollout_files(self.root, recent_dirs))
            missing = False
            for path in list(self.files):
                if os.path.dirname(path) in recent_dirs:
                    del self.files[path]
                    missing |= not path.endswith(".zst") and path not in recent
                elif not path.endswith(".zst"):
                    # Resumed rollouts keep their original directory.
                    try:
                        stamp = _file_stamp(os.stat(path, follow_symlinks=False))
                    except OSError:
                        stamp = None
                    if stamp:
                        self.files[path] = stamp
                    else:
                        del self.files[path]
                        missing = True
            if missing:
                self._inventory(now)
            else:
                self.files.update(recent)
        candidates = {}
        # A compressed twin or archive move keeps the rollout basename.
        # Prefer a plain copy so appends stay visible during compression.
        for path in sorted(self.files, key=lambda path: (path.endswith(".zst"), -self.files[path][0])):
            name = os.path.basename(path).removesuffix(".zst")
            session_id = _ROLLOUT_ID.search(name)
            candidates.setdefault(session_id[0].lower() if session_id else name, (path, self.files[path]))
        return candidates

    def _inventory(self, now):
        self.next_history_scan = now + HISTORY_SCAN_INTERVAL
        self.files = {path: stamp for root in self.roots for path, stamp in _rollout_files(root)}

    def _read_history(self, tasks):
        db = _open_history(self.cache_file) if any(persist for _, _, persist in tasks) else None
        zstd_error = getattr(run_models.zstd, "ZstdError", OSError)
        try:
            for path, stamp, persist in tasks:
                if self.stop.is_set():
                    return
                try:
                    summary = _read_summary(path, stamp, self.stop)
                except (OSError, EOFError, ValueError, OverflowError, zstd_error):
                    summary = None
                if summary is not None and persist and db is not None:
                    try:
                        with db:
                            db.execute("INSERT OR REPLACE INTO rollouts VALUES (?, ?, ?, ?, ?)",
                                       (path, *stamp, summary.metadata(), summary.details))
                        summary.cache_key = (self.cache_file, path, *stamp)
                        summary.details = None
                    except (OSError, sqlite3.Error):
                        pass
                self.history_results.put((path, stamp, summary))
        finally:
            if db is not None:
                db.close()

    def _collect_history(self):
        while True:
            try:
                path, stamp, summary = self.history_results.get_nowait()
            except Empty:
                return
            if summary is None:
                self.failed[path] = stamp
            else:
                self.failed.pop(path, None)
                self.history[path] = stamp, summary

    def _cached_history(self, path, stamp, window):
        entry = self.history.get(path)
        if entry is not None and entry[0] == stamp:
            try:
                return entry[1].for_window(window)
            except (ValueError, TypeError, IndexError, sqlite3.Error, zlib.error):
                # A damaged cache row is equivalent to a cache miss.
                self.history.pop(path, None)
        return None

    def _scan(self):
        start = SERVER_START_MS if self.start_override is None else self.start_override
        window = _UsageWindow.current(start)
        candidates = self._candidates(window.today)
        if self.history is None and candidates:
            self.history = _load_history(self.cache_file)
        # Check the workers before draining results. A worker finishing during
        # this pass can leave a completed task in the queue for the next pass.
        reading_history = self.history_worker is not None and self.history_worker.is_alive()
        repairing_live = self.repair_worker is not None and self.repair_worker.is_alive()
        if self.history is not None:
            self._collect_history()
        else:
            return
        rollouts, sessions, tasks, repairs = {}, {}, [], []
        observed_ms = limits = None
        usage = _empty_usage()
        for name, (path, stamp) in candidates.items():
            if self.stop.is_set():
                return
            mtime = stamp[0] // 1_000_000
            compressed = path.endswith(".zst")
            persist = compressed or mtime < window.cutoff
            entry = self._cached_history(path, stamp, window)
            needs_scan = entry is None and persist
            if entry is None and not compressed:
                entry = self.rollouts.get(path)
                if entry is None or entry.stamp != stamp or entry.window != window:
                    try:
                        entry = _read_rollout(path, stamp, entry, window,
                                              want_limits=observed_ms is None or mtime >= observed_ms)
                    except OSError:
                        usage["usage_partial"] = True
                        continue
                rollouts[path] = entry
                needs_scan |= entry.usage_partial
            if needs_scan:
                if self.failed.get(path) == stamp or (compressed and run_models.zstd is None):
                    usage["usage_partial"] = True
                else:
                    (tasks if persist else repairs).append((path, stamp, persist))
                    if compressed:
                        usage["history_scanning"] = True
            if entry is None:
                # Keep the previously seen copy visible while a compressed
                # replacement is being indexed.
                entry = self.sessions.get(name)
                if entry is None:
                    continue
                if entry.window != window:
                    continue
            sessions[name] = entry
            if entry.limits and (observed_ms is None or entry.observed_ms > observed_ms):
                observed_ms, limits = entry.observed_ms, entry.limits
            for key, value in entry.usage.items():
                usage[key] += value
            usage["today_sessions"] += bool(entry.usage["today_tokens"])
            if entry.usage_partial:
                usage["usage_partial"] = True

        # The bounded live scan can confirm fewer tokens at a sparse boundary
        # until its exact background summary arrives.
        lower = 0
        for key in _PERIOD_DAYS:
            usage[key] = lower = min(usage["all_time_tokens"], max(lower, usage[key]))
        self.rollouts, self.sessions = rollouts, sessions
        self.result = observed_ms, limits, usage

        if tasks and not reading_history:
            tasks.sort(key=lambda task: task[1][0], reverse=True)
            self.history_worker = Thread(target=self._read_history, args=(tasks,),
                                         name="codex-usage-history", daemon=True)
            self.history_worker.start()
        if repairs and not repairing_live:
            self.repair_worker = Thread(target=self._read_history, args=(repairs,),
                                        name="codex-usage-repair", daemon=True)
            self.repair_worker.start()

    def _history_active(self):
        return (any(worker is not None and worker.is_alive()
                    for worker in (self.history_worker, self.repair_worker))
                or not self.history_results.empty())

    def _run(self):
        try:
            while True:
                if not self.stop.is_set():
                    started = time.monotonic()
                    self._scan()
                    self.stop.wait(max(0, SCAN_INTERVAL - (time.monotonic() - started)))
                with self.lock:
                    if self.stop.is_set() or (time.monotonic() - self.last_read > 3 * SCAN_INTERVAL
                                              and not self._history_active()):
                        self.pending = False
                        return
        except Exception:
            with self.lock:
                self.pending = False
            raise

    def read(self):
        with self.lock:
            if self.stop.is_set():
                return self.result
            first = not self.last_read
            self.last_read = time.monotonic()
            if self.pending:
                return self.result
            self.pending = True
        if first:
            self._peek_limits()
        Thread(target=self._run, name="codex-usage", daemon=True).start()
        return self.result


_scanners_lock = Lock()
_scan_stop = Event()
_scan_start_override = None


@lru_cache(maxsize=8)
def _cached_scanner(root, stop, start_override):
    return _Scan(root, stop, start_override)


def _scanner(root):
    with _scanners_lock:
        return _cached_scanner(root, _scan_stop, _scan_start_override)


def reset_cache(reset_start=None):
    """Discard old scan results and wake their daemon workers so they can stop."""
    global _scan_stop, _scan_start_override
    with _scanners_lock:
        _scan_stop.set()
        _scan_stop = Event()
        _scan_start_override = reset_start
        _cached_scanner.cache_clear()


def _merge_limits(newer, older):
    merged = dict(newer or {})
    if not older:
        return merged
    if any(merged.get(key) and older.get(key) and merged[key] != older[key]
           for key in ("limit_id", "plan_type")):
        return merged
    if not merged.get("plan_type"):
        merged["plan_type"] = older.get("plan_type")
    if older.get("credits"):
        merged["credits"] = {**older["credits"], **{key: value
                             for key, value in _mapping(merged.get("credits")).items() if value is not None}}
    return merged


def _quota(scanner, context_used=None, context_window=None, current_chat_tokens=0):
    observed, local_limits, local_usage = scanner.read()
    fetched, live_limits, account_usage = scanner.live
    has_local_usage = bool(local_usage["all_time_tokens"] or local_usage["since_mcp_start_tokens"])
    source = ""
    values = {}
    if live_limits and (observed is None or fetched >= observed):
        source, observed = "rpc", fetched
        values = _merge_limits(live_limits, local_limits)
    elif local_limits:
        source = "rollout"
        values = _merge_limits(local_limits, live_limits)
    elif has_local_usage:
        source = "rollout"
    elif account_usage:
        source, observed = "rpc", fetched
    return {
        "available": bool(values or account_usage or has_local_usage or context_window or current_chat_tokens),
        "source": source,
        "observed_ms": observed,
        "fetched_ms": fetched or None,
        "plan_type": values.get("plan_type"),
        "primary": values.get("primary"),
        "secondary": values.get("secondary"),
        "credits": values.get("credits"),
        "limit_id": values.get("limit_id"),
        "limit_name": values.get("limit_name"),
        "rate_limit_reached_type": values.get("rate_limit_reached_type"),
        "rate_limit_reached": values.get("rate_limit_reached", False),
        "spend_control_reached": values.get("spend_control_reached", False),
        "warning_level": warning_level(values),
        "context_used": context_used,
        "context_window": context_window,
        "local_usage": dict(local_usage),
        "account_usage": account_usage,
        "current_chat_tokens": current_chat_tokens,
    }


def get_codex_quota(*, context_used=None, context_window=None, current_chat_tokens=0):
    return _quota(_scanner(codex_paths.sessions_root()), context_used, context_window, current_chat_tokens)


def _account_usage(raw):
    summary = _mapping(raw.get("summary"))
    lifetime = _count(_field(summary, "lifetimeTokens", "lifetime_tokens"))
    buckets = _field(raw, "dailyUsageBuckets", "daily_buckets")
    daily = {}
    if isinstance(buckets, list):
        for bucket in buckets:
            bucket = _mapping(bucket)
            day = _field(bucket, "startDate", "start_date", "date")
            tokens = _count(bucket.get("tokens"))
            if isinstance(day, str) and len(day) == 10 and tokens is not None:
                try:
                    daily[date.fromisoformat(day).isoformat()] = tokens
                except ValueError:
                    continue
    result = {}
    if lifetime is not None:
        result["lifetime_tokens"] = lifetime
    if daily:
        result["daily_buckets"] = [{"date": day, "tokens": daily[day]} for day in sorted(daily)[-31:]]
    return result or None


async def _optional_read(request, number, method, params):
    try:
        return _mapping(await asyncio.wait_for(request(number, method, params), ACCOUNT_READ_TIMEOUT))
    except (ValueError, OSError, asyncio.TimeoutError):
        # native_requests reports rejected RPCs as ValueError, including RpcError subclasses.
        return {}


async def _query(command, directory, env, *, limits_only=False):
    async with model_catalog.native_requests(command, directory, env) as request:
        reply = _mapping(await request(2, "account/rateLimits/read", None))
        raw = _field(reply, "rateLimits", "rate_limits")
        if not isinstance(raw, dict):
            raw = _mapping(_field(reply, "rateLimitsByLimitId", "rate_limits_by_limit_id")).get("codex")
        if not isinstance(raw, dict):
            raise ValueError("Missing Codex rate limits")
        limits = normalize_rate_limits(raw) or {}
        fetched = time.time_ns() // 1_000_000
        if limits_only:
            return fetched, limits, None
        usage = await _optional_read(request, 3, "account/usage/read", None)
        account = await _optional_read(request, 4, "account/read", {"refreshToken": False})
        account = _mapping(account.get("account"))
        if not limits.get("plan_type"):
            plan = _label(_field(account, "planType", "plan_type"))
            if plan:
                limits["plan_type"] = plan
        return fetched, limits, _account_usage(usage)


async def fetch_live_usage(cwd="", *, limits_only=False):
    """Run the three read-only account methods for an explicit refresh."""
    cli = executables.executable("codex")
    if not cli:
        raise FileNotFoundError("Codex CLI")
    directory = model_catalog.project_directory("", cwd) or Path.cwd()
    command = executables.codex_command(cli)
    env = codex_paths.codex_environment()
    scanner = _scanner(codex_paths.sessions_root())
    query = _query(command, directory, env, limits_only=True) if limits_only else _query(command, directory, env)
    result = await asyncio.wait_for(query,
                                    model_catalog.TIMEOUT + 2 * ACCOUNT_READ_TIMEOUT)
    with scanner.lock:
        if result[0] >= scanner.live[0]:
            scanner.live = (result[0], result[1], scanner.live[2]) if limits_only else result
    if limits_only:
        return result[1]
    return _quota(scanner)
