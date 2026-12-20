"""Match actual real -> generated -> real Present runs across pipe reads."""
from dataclasses import dataclass
from math import ceil
from statistics import fmean, median


@dataclass(slots=True)
class Pair:
    end: float
    span: float                  # WGC timestamps of successive real frames
    gap: float                   # real -> first generated (0 when real-only)
    count: int
    lag: float | None            # source -> real Present
    arrival: float | None        # hand-off relative to the previous real Present
    delay: float | None          # scheduled content -> real Present
    other: float                 # worst subsequent interval, or real-only gap
    broken: bool
    ready_from_content: float | None  # hand-off relative to previous scheduled content

    def step(self, period):
        return period / (1 + self.count)

    def late(self, period):
        # A warning just ahead of the 180 Low interval budget, never faster
        # than a reasonable tolerance on the pair's own intended cadence.
        step = self.step(period)
        return self.gap > max(1.25*step, min(.0053, step+.0022))


class PairTracker:
    def __init__(self):
        self.previous = self.first = self.last = None
        self.count = 0
        self.other = 0.
        self.broken = False

    def push(self, row):
        t, made, source = row
        if self.last is not None and t <= self.last:
            self.__init__()
        pair = None
        prev = self.previous
        if prev is not None:
            seq = getattr(row, "sequence", None)
            if seq is not None and seq != getattr(prev, "sequence", seq-1)+1:
                self.broken = True
            if made and not self.count:
                self.first = row
            else:
                self.other = max(self.other, t-self.last)
            if made:
                self.count += 1
            else:
                stamp, _, origin = prev
                span = source-origin if 0 < origin < source else 0.
                lag = t-source if 0 < source <= t else None
                gap = self.first[0]-stamp if self.first else 0.
                arrival = delay = ready_from_content = None
                # A dropped pair or a presenter restart cannot be attributed
                # to the work between this hand-off and the first Present.
                if not self.broken and seq is not None:
                    delay = t-row.content
                    if (self.first and getattr(self.first,"sequence",None)==seq
                            and hasattr(prev,"sequence") and row.ready==self.first.ready
                            and 0 <= self.first[0]-row.ready < .1):
                        arrival = row.ready-stamp
                        ready_from_content = row.ready-prev.content
                pair = Pair(t,span,gap,self.count,lag,arrival,delay,self.other,self.broken,
                            ready_from_content)
        if not made:
            self.previous, self.first = row, None
            self.other, self.count, self.broken = 0., 0, False
        self.last = t
        return pair


def cadence(spans):
    # At 120 FPS on 180 Hz a source can alternate 5.56 / 11.11 ms.
    # The median of an odd-sized batch would call that either 180 or 90.
    mid = median(spans)
    return fmean(s for s in spans if mid*.4 <= s <= mid*2.15)


def summarize(pairs):
    """Only relative timing and counts. No QPC epochs, IDs or motion history."""
    spans = [p.span for p in pairs if p.span > 0]
    if len(spans) < 5:
        return None
    period = cadence(spans)
    valid = [p for p in pairs if p.arrival is not None]
    late = [p for p in valid if p.late(period)]
    result = dict(pairs=len(pairs), timed=len(valid), late=len(late),
                  discontinuous=sum(p.broken for p in pairs),
                  no_generated=sum(p.count == 0 for p in pairs),
                  later_slow=sum(bool(p.count) and p.other > max(.00556,1.5*p.step(period))
                                 for p in pairs),
                  long_source=sum(p.span > period*1.25 for p in late))
    if valid:
        first = sorted(p.gap for p in valid)
        arrival = median(p.arrival for p in valid)
        after = median(p.gap-p.arrival for p in valid)
        # Compare each stage to its own median. A long source interval can
        # overlap an enqueue shift. Neither identifies the cost of GPU work.
        result.update(first_p95_ms=round(1000*first[ceil(.95*len(first))-1],3),
                      arrival_ms=round(1000*arrival,3), after_ms=round(1000*after,3),
                      enqueue_shift=sum(p.arrival-arrival >= p.gap-p.arrival-after for p in late))
        if late:
            result.update(late_arrival_ms=round(1000*fmean(p.arrival for p in late),3),
                          late_after_ms=round(1000*fmean(p.gap-p.arrival for p in late),3))
    return result
