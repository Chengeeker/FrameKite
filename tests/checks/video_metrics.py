"""In-memory statistics for a single, already selected video test session.

Only feed this instance the events of the session for 'source'. It does not open
a browser, request a URL, or create a capture/engine. "shown" counts submissions,
not distinct pictures or physical scan-outs. Percentiles describe rates over
roughly one second, not percentiles of individual frame times or "1% Low".
"""
from collections import Counter, defaultdict
import math
import statistics
import time


COUNTERS = ("arrived", "accepted", "generated", "shown", "inserted", "missed", "late", "skipped",
            "cuts", "minor", "offGrid", "stale", "reanchors", "repairs", "dropped", "textOnly", "subtle")
GAUGES = ("source", "fps", "target", "delay", "inference", "enhanceMs", "analyzedWidth")
FLAGS = ("locked", "enhancing", "vsrUnavailable", "enhanceOnly", "paused", "nativeClock")
STATES = ("Starting", "Waiting", "Bypass", "Interpolating", "Stopped", "Failed")


def distribution(values):
    if not values:
        return {}
    seq = sorted(values)

    def percentile(fraction):
        offset = (len(seq)-1)*fraction
        lo = int(offset)
        return seq[lo]+(seq[math.ceil(offset)]-seq[lo])*(offset-lo)

    low, high = percentile(.05), percentile(.95)
    stats = dict(min=seq[0], p05=low, p50=percentile(.5), p95=high, max=seq[-1],
                 mean=statistics.fmean(seq), sd=statistics.pstdev(seq), spread=high-low)
    return dict(n=len(seq), **{key: round(value, 2) for key, value in stats.items()})


def differences(values):
    if not values:
        return {}
    return dict(distribution(values),
                negative_pct=round(100*sum(x < -1e-6 for x in values)/len(values), 1),
                at_most_2_pct=round(100*sum(x <= 2+1e-6 for x in values)/len(values), 1))


class VideoMetrics:
    """Consume the panel's one pinned stream; extra fields must be named explicitly."""

    def __init__(self, source, *, counters=(), gauges=()):
        self.source = source
        self.counters = tuple(dict.fromkeys((*COUNTERS, *counters)))
        self.gauges = tuple(dict.fromkeys((*GAUGES, *gauges)))
        self._rows = []
        self._active = None
        self._worker = None
        self._epoch = 0
        self._paused = False
        self._clock = None
        self._ended = False
        self._startup = Counter()
        self._events = Counter()

    def observe(self, event, now=None):
        kind = event.get("type")
        if self._ended or kind not in ("connecting", "active", "resizing", "paused", "rates", "done"):
            return
        if kind == "done":
            self._ended = True
            return
        if (not self.source.still_selected()
                or (kind in ("connecting", "resizing") and event.get("hwnd") != self.source.hwnd)
                or (kind == "active" and event.get("source") != self.source.target)
                or (kind == "rates" and self._worker is not None
                    and event.get("worker", self._worker) != self._worker)):
            self._ended = True  # Never follow a later foreground window.
            self._events["unselected"] += 1
            return
        t = time.monotonic() if now is None else now
        if kind != "rates":
            self._events[kind] += 1
            if kind == "active":
                worker = event.get("worker")
                if type(worker) is not int or worker <= 0:
                    self._ended = True
                    return
                if self._active is None:
                    self._active = t
                if worker != self._worker:
                    self._epoch += 1
                self._worker, self._paused = worker, False
            elif kind == "paused":
                self._paused = True
            else:
                self._worker = None
            return

        state = event.get("state")
        if state not in STATES:
            state = "Other"
        if self._worker is None:
            self._startup[state] += 1
            return

        # Do not retain arbitrary event strings, application names, handles or IDs.
        values = {}
        for key in self.counters + self.gauges:
            value = event.get(key)
            if type(value) in (float, int) and 0 <= value < 2**63:
                values[key] = value
        for key in FLAGS:
            if type(event.get(key)) is bool:
                values[key] = int(event[key])
        # Use the worker clock whenever supplied. The old host only exposes the
        # timestamp at which the consumer received each report.
        ms = event.get("elapsedMs")
        native = type(ms) in (float, int) and 0 <= ms < 2**53
        values.update(paused=int(self._paused), nativeClock=int(native))
        last, prior, _, old = self._rows[-1] if self._rows else (t, None, None, {})
        if prior == self._epoch and (native != old["nativeClock"] or any(
                values[k] < old[k] for k in self.counters if k in values and k in old)):
            self._epoch += 1
        if native:
            if prior == self._epoch and ms < self._clock:
                self._epoch += 1
            if prior != self._epoch:
                t = max(t, last)
            else:
                t = last + (ms-self._clock)/1000
            self._clock = ms
        if prior == self._epoch and t-last > 2:
            self._epoch += 1
        self._rows.append((max(t, last), self._epoch, state, values))

    def summary(self, warmup=0):
        """Ignore pre-activation, count zero-rate stalls and never bridge a reset."""
        rows = [row for row in self._rows if row[0] >= self._active+warmup]
        info = dict(samples=len(rows), events=dict(self._events), before_output=dict(self._startup))
        if not rows:
            return info

        points, rates = defaultdict(list), defaultdict(list)
        elapsed, totals = Counter(), Counter()
        windows = []
        left = 0
        for i, (stamp, epoch, state, data) in enumerate(rows):
            for key in self.gauges + FLAGS:
                if key in data:
                    points[key].append(data[key])
            if data.get("source", 0) and "fps" in data:
                points["gain"].append(data["fps"]-data["source"])
            if not i or epoch != rows[i-1][1]:
                left = i
                continue
            prev, _, _, old = rows[i-1]
            for key in self.counters:
                if key in data and key in old:
                    elapsed[key] += stamp-prev
                    totals[key] += data[key]-old[key]

            # Use windows of at least one second, not a fixed number of reports.
            while left+1 < i and stamp-rows[left+1][0] >= 1-1e-7:
                left += 1
            t0, _, _, base = rows[left]
            if stamp-t0 < 1-1e-7:
                continue
            delta = {k: (data[k]-base[k])/(stamp-t0) for k in self.counters
                     if k in base and k in data and data[k] >= base[k]}
            for key, value in delta.items():
                rates[key].append(value)
            if "shown" in delta and "accepted" in delta:
                windows.append(delta["shown"]-delta["accepted"])

        return dict(info, seconds=round(rows[-1][0]-rows[0][0], 2),
                    segments=len({row[1] for row in rows}),
                    states=dict(Counter(row[2] for row in rows)),
                    flags_pct={k: round(100*statistics.fmean(points[k]), 1) for k in FLAGS if points[k]},
                    gauges={k: distribution(points[k]) for k in self.gauges if points[k]},
                    counters={k: dict(total=totals[k], per_s=round(totals[k]/elapsed[k], 2),
                                      seconds=round(elapsed[k], 2), rate=distribution(rates[k]))
                              for k in self.counters if elapsed[k] > 0},
                    fps_minus_source=differences(points["gain"]),
                    shown_minus_accepted=differences(windows))
