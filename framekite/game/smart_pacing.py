"""Use real Present pairs to decide when a small SM reserve is worth keeping."""
from collections import deque
from statistics import median

from framekite.diagnostics.pair_timing import PairTracker, cadence
from framekite.game.profiles import ORIGINAL_PACING, RESPONSIVE_PACING, STEADY_PACING


TURN_SETTLE = 1.5
MAX_EXTRA = .0055  # Estimate for the controller. The native request is a boolean.


class SmartPacing:
    """One controller thread. Never generate Present events or edit HUD samples.

    Each sample is (external Present QPC, generated, captured source QPC).
    The first interpolated frame and its hand-off determine the reserve.
    Consecutive real frames may be intentional protection or a source stall.
    """
    def __init__(self, start, *, first_pacing=ORIGINAL_PACING):
        self.first_pacing = first_pacing
        self.reset(start)

    def reset(self, now):
        self.after = now
        self.tracker = PairTracker()
        self.pairs = []
        self.quiet_since = None
        self.last_seen = now
        self.last_window = now
        self.blocked_until = now
        self.baseline_lag = None
        self.expensive = False
        self.was_turning = False
        self.resume = now
        self.capture_hz = 0
        self.ready_history = deque(maxlen=280)
        self.delivery_target = 0.
        self.regulating = False
        self.trimming = False
        self.until = self.next_request = self.last_late = 0.
        self.baseline_delay = self.target = 0.
        self.overloaded = False
        self.fast_until = now
        self.needs = deque(maxlen=300)

    def _ingest(self, rows):
        for row in rows:
            if row[0] < self.after:
                continue
            previous = self.tracker.previous
            if previous and not 0 < row[0]-previous[0] < .10:
                self.pairs.clear()
                self.tracker = PairTracker()
            if pair := self.tracker.push(row):
                self.pairs.append(pair)

    def _trim(self, now, pairs, period, lag):
        """High-rate feedback. Request time is not a promised buffer size.

        The presenter ramps up while smooth is requested and decays after.
        Read back the *actual* content lag before another bounded request.
        No delayed frame is ever resubmitted and no input rate is forced.
        """
        timed = [p for p in pairs if p.arrival is not None and p.delay is not None]
        if (len(timed) < .8*len(pairs) or not 0 <= now-pairs[-1].end <= .40
                or now-timed[-1].end > .40):
            return "timing" if self.trimming else None
        delay = median(p.delay for p in timed)
        late = [p for p in timed if p.late(period)]
        arrival = median(p.arrival for p in timed)
        # Holding a queue cannot fill a pair with no interpolated output.
        # Do not pay for a reserve if those gaps already dominate the tail.
        skipped = sum(not p.count and p.other > .00556 for p in pairs)
        if skipped >= max(2,.06*len(pairs)) and skipped >= len(late):
            self.blocked_until = now+.65
            return "skipped" if self.trimming else None
        # Look for recoverable shifts. Subsequent frames, a lost source
        # pair or a stall several beats long cannot justify a bigger queue.
        shifts = [p for p in late if p.gap < 1.5*period and
                  (p.arrival > arrival+.0008 or p.span > 1.25*period)]
        stressed = len(late) > .42*len(timed) or sum(
            p.other > max(.0056, 1.7*p.step(period)) for p in timed) > .12*len(timed)
        if stressed and self.overloaded:
            self.blocked_until = now+1.5
            return "overload" if self.trimming else None
        self.overloaded = stressed
        start = not self.trimming
        if start:
            if (now < self.blocked_until or lag > .024 or delay > .024
                    or len(shifts) < 2 or stressed):
                return None
            self.baseline_lag, self.baseline_delay = lag, delay
            # The tail of an *already delayed* pair includes intentional
            # waiting. Learn the short post-hand-off cost only at entry.
            costs = sorted(p.gap-p.arrival for p in shifts)
            self.floor_cost = min(.005, costs[len(costs)//4])
            self.needs.clear()
            self.target = 0.
            self.trimming = True
        extra = delay-self.baseline_delay
        costly = lag > self.baseline_lag+.0065 or extra > MAX_EXTRA+.0009
        if lag > .030 or (costly and self.expensive):
            self.blocked_until = now+2.
            return "lag"
        self.expensive = costly
        # An on-time first Present can still have used most of its margin.
        # Estimate what its gap would have been at the original delay. This
        # prevents repeated remove / re-learn cycles while WGC still jitters.
        for p in timed:
            predicted = p.ready_from_content+self.floor_cost-self.baseline_delay
            if (max(.0053,1.25*p.step(period)) < predicted < 1.65*period
                    and (p.arrival > arrival+.0007 or p.span > 1.25*period)):
                self.needs.append((p.end,predicted))
        while self.needs and self.needs[0][0] < now-1.6:
            self.needs.popleft()
        if len(self.needs) >= 2:
            self.last_late = now
            gap = sorted((n for _,n in self.needs),reverse=True)[1]
            self.target = min(MAX_EXTRA, max(.0015,gap-.00455))
        elif start:
            self.last_late = now
            self.target = .0015
        elif now-self.last_late > .45:
            return "steady"
        # Budget for decay while the CSV batch was in flight. The actual
        # last few Presents react sooner than a whole-window median.
        age = max(0.,now-timed[-1].end)
        current = median(p.delay for p in timed[-5:])-self.baseline_delay
        current -= min(.0007,age/period*.00005)
        deficit = self.target-current
        # At most one short request per fresh batch. A timer releases it
        # independently of trace batches, including if capture goes quiet.
        if (not costly and not stressed and now >= self.next_request
                and now-self.last_late < .3 and deficit > .00015):
            # Aim at the middle of the next feedback interval. Saturate
            # duration instead of chasing a late sample with a long hold.
            beats = max(2, min(10, round((deficit+.125/period*.00005)/.00035)))
            self.until = now+min(.09, beats*period)
            self.next_request = now+.21
        return "late_first" if start else None

    def decide(self, now, rows, active, *, foreground=True, turning=False):
        """Return a reason to toggle, or None. Measurements are in seconds."""
        if not foreground or turning:
            self.reset(now)
            self.was_turning = turning and foreground
            # Reject stale timing samples from the burst of movement.
            self.after = now+.35
            return ("turn" if turning else "background") if active else None
        if self.was_turning and self.first_pacing:
            # Rebuild a reserve only from fresh post-motion pairs.
            self.reset(now)
            self.resume = now+TURN_SETTLE
            self.after = self.resume-.5
            self.last_seen = self.last_window = self.after
        if now < self.after:
            return None
        if not rows:
            if now-self.last_seen > .8:
                self.reset(now)
                return "no_samples" if active else None
            return None
        self.last_seen = now
        self._ingest(rows)
        # A stalled source can keep sending isolated real frames without
        # ever completing a usable window. Do not hold a reserve for them.
        # A verified 90/120 Hz source already delivers 20-30 real pairs
        # per trace batch. Waiting for a second batch misses short bursts.
        high_rate=self.first_pacing==STEADY_PACING and 75<=self.capture_hz<=170
        minimum = .18 if high_rate and not active else .21 if self.trimming else .40
        incomplete = not self.pairs or self.pairs[-1].end-self.pairs[0].end<minimum
        if ((incomplete and now-self.last_window>=1.) or
                (self.tracker.previous is not None and now-self.tracker.previous[0]>.8)):
            self.reset(now)
            return "no_pairs" if active else None
        if incomplete or now < self.resume:
            return None
        self.last_window = now
        pairs, self.pairs = self.pairs, []
        spans = [p.span for p in pairs if p.span>0]
        lags = [p.lag for p in pairs if p.lag is not None]
        generated = [(p.gap,p.count) for p in pairs if p.count]
        # Avoid buffering sustained low source FPS, real-only guard output or
        # unreliable source clocks. Never assume a 60 FPS game.
        if (len(spans)<.8*len(pairs) or len(lags)<.8*len(pairs) or len(generated)<.75*len(pairs)
                or len(spans)<12 or median(spans)>.026):
            self.quiet_since = None
            if active:
                self.blocked_until = now+2.
                return "source"
            return None
        period = cadence(spans) if self.first_pacing else median(spans)
        lag = median(lags)
        if self.first_pacing==RESPONSIVE_PACING:
            # Brief WGC dips must not turn a 90 ms intervention into an
            # unbounded legacy hold. Require a sustained return to low FPS.
            if 1/185 <= period <= 1/69:
                self.fast_until = now+1.6
                if active and not self.trimming:
                    return "cadence"
                return self._trim(now,pairs,period,lag)
            if self.trimming:
                return "cadence"
            if now < self.fast_until or period < 1/185:
                return "cadence" if active else None
        # Adaptive and screen-limited output may use several multipliers
        # within one batch. Compare each first gap with its own target.
        slow = 0
        for gap,n in generated:
            step = period/(1+n)
            slow += gap>max(1.7*step,step+.0025)
        steady = self.first_pacing==STEADY_PACING and 1/185 <= period <= 1/69
        # The original and lower-rate paths keep the native reserve. At high
        # rates, consider the first frame's remaining delivery margin as well.
        # Never count missing pairs, stale data or broken sequences as evidence.
        budget = False
        if steady:
            timed = [p for p in pairs if p.arrival is not None]
            if len(timed)<.8*len(pairs) or not 0 <= now-timed[-1].end <= .40:
                return "timing" if active else None
            misses = sum(p.late(period) and 1/180 < p.gap < 1.5*period for p in timed)
            skipped = sum(not p.count and p.other>1/180 for p in pairs)
            if skipped>=max(2,.06*len(pairs)) and skipped>=misses:
                self.blocked_until = now+.65
                return "skipped" if active else None
            budget = misses>=max(2,.03*len(timed)) and lag<.022
            if 75<=self.capture_hz<=170:
                risk=self._delivery(now,timed,period)
                budget=budget or (risk and lag<.016)
            slow = sum(p.gap>max(1.7*p.step(period),p.step(period)+.0025) for p in timed)
        if not active:
            if now < self.blocked_until:
                return None
            original = slow>=max(2,.05*len(generated))
            if (original or budget) and lag<.030:
                self.quiet_since = None
                self.baseline_lag = lag
                self.expensive = False
                self.blocked_until = now+2.
                return "late_first" if original else "first_budget"
            return None

        # This measures time from capture to real Present, not end-to-end input.
        # Back off if the reserve is unusually expensive, or if it failed.
        # One short batch can cross a refresh boundary. Require consecutive
        # costly batches for the relative limit, but respect the absolute cap.
        costly = self.baseline_lag is not None and lag>self.baseline_lag+(.012 if steady else .016)
        sustained = costly and self.expensive
        self.expensive = costly
        if steady and (lag>.032 or sustained):
            self.blocked_until = now+5.
            return "lag"
        if now >= self.blocked_until:
            if lag>.038 or sustained:
                self.blocked_until = now+5.
                return "lag"
            if slow>.30*len(generated):
                self.blocked_until = now+5.
                return "overload"
        # Output regularity alone cannot tell us when to stop: look upstream
        # of the presenter, so a successful correction does not cancel itself.
        jitter = sum(s>period*1.23 for s in spans)
        if slow or budget or jitter>=max(2,.05*len(spans)):
            self.quiet_since = None
        elif self.quiet_since is None:
            self.quiet_since = now
        elif now-self.quiet_since>=3.:
            self.quiet_since = None
            # The reserve drains gradually. After a healthy release one
            # batch is enough to debounce. Lag/overload keep their own limits.
            self.blocked_until = now+(.32 if high_rate else 2.)
            return "steady"
        return None

    def _delivery(self, now, timed, period):
        """Estimate the necessary delay from actual pre-Present hand-offs.

        Hand-off minus previous content time excludes intentional waiting.
        Reserve about 1 ms of an interval for the first GPU submission and
        1 ms for decay until fresh feedback. A single stall must not determine
        the budget for the whole window.
        """
        for p in timed:
            if (p.ready_from_content is not None and p.delay is not None
                    and 0<p.span<=1.8*period and 0<p.ready_from_content<min(.025,2*period)):
                self.ready_history.append((p.end,p.ready_from_content))
        while self.ready_history and self.ready_history[0][0]<now-2.4:
            self.ready_history.popleft()
        if len(self.ready_history)<16:
            self.delivery_target=0.
            return False
        values=sorted(x for _,x in self.ready_history)
        high=values[-max(2,1+len(values)//50)]
        # Limit both the absolute target and what this intervention can
        # add. Age and input jitter are checked again on every trace batch.
        target=max(.0075,.77*period,high-.00345)
        base=self.baseline_lag
        self.delivery_target=min(.012,period+.003,target,base+.0035 if base else .012)
        exposed=sum(.00465<=p.gap<1.5*period and p.arrival>.0035 for p in timed)
        return exposed>=max(2,.04*len(timed)) and self.delivery_target>median(p.delay for p in timed)+.0004

    def _reserve(self, now, rows):
        """A bounded reserve on high-rate sources with a current trace.

        The engine grows the reserve in steps and drains it after release.
        Limit each request using the most recent measured wait, without
        blocking the capture, presenter or input threads.
        """
        if not rows or now<self.next_request:
            return
        real=[r for r in rows if not r[1] and 0<r[2]<=r[0] and getattr(r,"content",0)>0]
        if len(real)<6 or not 0<=now-real[-1][0]<.35:
            self.until=0.
            return
        period=1/self.capture_hz
        delay=median(r[0]-r.content for r in real[-7:])
        lag=median(r[0]-r[2] for r in real)
        # Leave enough time for the next source and the first generated
        # picture. Budget only the decay before the next trace becomes due.
        target=self.delivery_target or min(.0115,.0025+period)
        if self.baseline_lag is not None:
            target=min(target,self.baseline_lag+.0035)
        deficit=target-delay+min(.0011,.14/period*.00005)
        self.until=0.
        if deficit>.00012 and lag<target+.0018:
            frames=min(9,max(1,round(deficit/.00033)))
            self.until=now+min(.1,period*frames)
        self.next_request=now+.18

    def update(self, now, rows, worker, applied, foreground, turning, meter):
        # One logical intervention may have several short requests. The
        # GUI records state transitions, not each individual control write.
        active = self.trimming or self.regulating or bool(applied["smooth"])
        reason = self.decide(now, rows, active, foreground=foreground, turning=turning)
        if self.regulating and not self.capture_hz and not reason:
            # Loss of the local timing signal cannot promote a bounded
            # intervention to an unbounded continuous request.
            reason="timing"
        if not self.capture_hz:
            self.ready_history.clear()
            self.delivery_target=0.
        if reason and active:
            self.trimming = self.regulating = False
            self.until = self.next_request = 0.
            self.expensive = False
            self.baseline_lag=None
        if now >= self.until:
            self.until = 0.
        enabled = not active if reason else active
        if enabled and self.first_pacing==STEADY_PACING and 75<=self.capture_hz<=170:
            self.regulating=True
            self._reserve(now,rows)
        elif self.regulating:
            self.regulating=False
            self.until=self.next_request=0.
        value = int(now < self.until if self.trimming or self.regulating else enabled)
        if applied["smooth"] != value:
            worker.stdin.write(f"smooth={value}\n")
            worker.stdin.flush()
            applied["smooth"] = value
        if reason:
            meter.report("stabilizer",active=enabled,reason=reason)

    def wait(self, now, default):
        return min(default, max(0.,self.until-now)) if self.until else default
