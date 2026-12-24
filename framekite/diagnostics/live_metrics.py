"""Per-Present counters and optional, local-only snapshots for our own DLSS-G worker."""
from collections import deque
import math
import queue
import statistics
import time

BASE_LABELS = {"game": "游戏", "capture": "捕获", "present": "实帧"}
FPS_WINDOW = .4
FAST_PERIOD = .10
# No consumer display runs anywhere near this. A chain faster than this is a
# helper surface (compositor, UI overlay), never the game's presented frames.
PLAUSIBLE_FPS = 1000.0
# Low-frame scoring looks at the last few seconds, and ignores gaps that are
# almost certainly not a measured frame: a suspended process, a lost sample, or
# a mode switch. A real stutter is far shorter than this and is still counted.
LOW_WINDOW = 5.0
LOW_FLOOR_FPS = 1.0


def marked_pacing(report):
    """Post-process a local mark only. The UI's rolling rates remain unchanged."""
    frames, mark = report.get("frames"), report.get("marker_seconds")
    if (not isinstance(frames,list) or type(mark) not in (int,float)
            or not 0 <= mark <= 1e10 or len(frames) > 48000):
        return None
    gaps = []
    previous = None
    for index,row in enumerate(frames):
        if not isinstance(row,(list,tuple)) or len(row)!=3:
            return None
        stamp,us,kind = row
        if (type(stamp) not in (int,float) or not 0 <= stamp <= 1e10 or type(us)!=int
                or not 0 <= us <= 10**12 or type(kind)!=int or kind not in (0,1)):
            return None
        if us and previous is not None and mark-5 <= stamp <= mark+5:
            gaps.append((us,previous,kind,index))
        previous = kind
    if len(gaps)<100:
        return None
    gaps.sort(key=lambda row:row[0],reverse=True)
    tail = gaps[:math.ceil(len(gaps)/100)]
    first = {i:us for us,a,b,i in tail if a==0 and b==1}
    result = dict(count=len(tail),first=len(first),
                  real_only=sum(a==b==0 for _,a,b,_ in tail),
                  mean_ms=statistics.fmean(x[0] for x in tail)/1000)
    stages = report.get("first_stages")
    if first and isinstance(stages,list) and len(stages)<=len(frames):
        matched = {}
        for item in stages:
            if (not isinstance(item,(tuple,list)) or len(item)!=3 or
                    any(type(v) is not int for v in item)):
                continue
            i,span,enqueue = item
            if (i in first and 0<=span<1_000_000 and -100_000<=enqueue<=first[i]
                    and first[i]-enqueue<=100_000):
                matched[i] = (enqueue,first[i]-enqueue)
        if matched:
            result.update(timed=len(matched),
                          arrival_ms=statistics.fmean(x[0] for x in matched.values())/1000,
                          after_ms=statistics.fmean(x[1] for x in matched.values())/1000)
    return result


class FrameRates:
    """Independent QPC histories. Never join intervals from different clocks."""
    def __init__(self):
        self.output = deque(maxlen=48000)
        self.real = deque(maxlen=12000)
        self.capture = deque(maxlen=12000)
        self.chains = {}
        self.primary = None

    def add(self, records):
        for stamp, generated, source in records:
            if not math.isfinite(stamp) or stamp <= 0:
                continue
            if self.output and stamp < self.output[-1]:
                self.output.clear()
                self.real.clear()
                self.capture.clear()
            if self.output and stamp == self.output[-1]:
                continue
            self.output.append(stamp)
            if not generated:
                self.real.append(stamp)
                # WGC timestamps can repeat. Use the compositor clock only,
                # never a post-Present timestamp to fill in a missing source.
                if (0 < source <= stamp and
                        (not self.capture or source > self.capture[-1])):
                    self.capture.append(source)
        if self.output:
            start = self.output[-1]-30
            for stream in (self.output, self.real, self.capture):
                while stream and stream[0] < start:
                    stream.popleft()

    def add_game(self, records, boundary, now):
        """DXGI may have several swap chains; pick one, never add their rates."""
        for stamp, chain in records:
            if not chain or not boundary <= stamp <= now:
                continue
            if chain not in self.chains:
                if len(self.chains) >= 8:
                    oldest = min(self.chains, key=lambda key:self.chains[key][-1])
                    del self.chains[oldest]
                self.chains[chain] = deque(maxlen=12000)
            stream = self.chains[chain]
            if not stream or stamp > stream[-1]:
                stream.append(stamp)
        for key, stream in list(self.chains.items()):
            while stream and stream[0] < now-30:
                stream.popleft()
            if not stream:
                del self.chains[key]

    def _game_stream(self, now):
        # A small hysteresis avoids alternating between two similarly busy
        # chains. The rate is computed between events, never buffer arrivals.
        #
        # Prefer chains whose rate is physically possible. A helper chain can
        # present thousands of times a second (compositor or UI overlays), and
        # picking it by event count alone reported rates like 3278 fps.
        scores = {}
        for key, stream in self.chains.items():
            if now-stream[-1] > .7 or stream[-1]-stream[0] < .35:
                continue
            count = 0
            for stamp in reversed(stream):
                if stamp < stream[-1]-1:
                    break
                count += 1
            if count < 10:
                continue
            rate = FrameRates.current(stream)
            if rate is None or rate > PLAUSIBLE_FPS:
                # Far above any real display: this is not the game's main chain.
                continue
            scores[key] = count
        if not scores:
            return None
        best = max(scores, key=scores.get)
        if scores.get(self.primary,0) * 1.15 < scores[best]:
            self.primary = best
        return self.chains[self.primary]

    @staticmethod
    def current(stream):
        """FPS from elapsed QPC time, including the interval crossing the left edge."""
        if len(stream) < 2:
            return None
        end = stream[-1]
        for count, stamp in enumerate(reversed(stream)):
            if stamp <= end-FPS_WINDOW:
                break
        elapsed = end-stamp
        return round(count/elapsed, 2) if elapsed >= .20 else None

    @staticmethod
    def measure(stream, end):
        if len(stream) < 2 or end - stream[-1] >= 1:
            return None, None
        fps = FrameRates.current(stream)
        # Score the recent window only. The history holds unavoidable gaps
        # (level loads, alt-tab, overlay pauses); ranking the worst 1% across
        # all of it turned a single 250 ms stall into a single-digit Low that
        # never recovered for the rest of the session.
        points = [stamp for stamp in stream if stamp >= end-LOW_WINDOW]
        if len(points) < 2:
            points = list(stream)[-2:]
        n = len(points)-1
        # A 1% tail needs enough samples to be meaningful. Below 100 frames the
        # "worst 1%" is a single frame, which is noise rather than a
        # measurement, so report nothing instead of a misleading number.
        if n < 100:
            return fps, None
        gaps = [b-a for a,b in zip(points,points[1:])]
        # Drop gaps far beyond any plausible frame time: a lost wake-up or a
        # suspended process is not a measured slow frame.
        limit = 1/LOW_FLOOR_FPS
        gaps = [gap for gap in gaps if gap <= limit] or gaps
        slow = sorted(gaps,reverse=True)[:math.ceil(len(gaps)/100)]
        return fps, round(1/statistics.fmean(slow), 2)

    def sample(self):
        end = self.output[-1] if self.output else 0
        fps, low = self.measure(self.output,end)
        base, base_low = self.measure(self.real,end)
        return dict(fps=fps, low=low, base=base, base_low=base_low)

    def hud_sample(self, now):
        result = self.sample()
        result.update(base_source="present", present_low=result["base_low"])
        # A discontinued WGC clock must not obscure a live sequence of real
        # Presents, or keep labelling those frames as fresh captures.
        if self.capture and self.output[-1]-self.capture[-1] <= .7:
            fps, low = self.measure(self.capture, self.output[-1])
            if fps is not None or result["base"] is None:
                result.update(base_source="capture", base=fps, base_low=low, capture_low=low)
        game = self._game_stream(now)
        if game:
            fps, low = self.measure(game, game[-1])
            result.update(base_source="game", base=fps, base_low=low)
        return result


def same_output(stream, trace):
    """A fast DXGI chain is eligible only if it agrees with the real SM trace.

    Compare counts in a shared QPC interval, never two rolling rates whose
    endpoints can be hundreds of milliseconds apart. Allow boundary events.
    """
    if not stream or not trace:
        return False
    end = min(stream[-1], trace[-1])
    start = max(end-1., stream[0], trace[0])
    if end-start < .30 or abs(stream[-1]-trace[-1]) > .65:
        return False
    def count(rows):
        n = 0
        for t in reversed(rows):
            if t < start:
                break
            n += t <= end
        return n
    actual = count(trace)
    return actual >= 10 and abs(count(stream)-actual) <= max(2, actual*.02)


class LiveTools:
    """One controller thread owns all capture resources. GUI only queues requests."""
    def __init__(self, *, native_counter=False):
        self.native_counter = native_counter
        self.requests = queue.SimpleQueue()
        self.metrics_enabled = not native_counter
        self.trace = self.proof = None
        self.batch = None
        self.game_pid = None
        self.worker_pid = None
        self.game_trace = None
        self.game_error = None

    def reset_rates(self):
        """Begin a new HUD window on startup, manual mode change or focus return."""
        self.rates = FrameRates()
        self.presenter = FrameRates()
        self.next_fast = 0.
        self.last_fast = None
        self.next_emit = 0.
        self.trace_active = False
        # Windows monotonic() and the presenter's QPC stamps share an origin.
        # A delayed pipe read can contain both old and new mode samples.
        self._boundary = time.monotonic()
        self._ready_at = None

    def _add_rates(self, records):
        if self._ready_at is None:
            first = next((t for t, _, _ in records if t >= self._boundary), None)
            if first is None:
                return
            # Start the short warm-up at the first new Present, even when
            # creating the worker took several seconds. Never trim later hitches.
            self._ready_at = first + .5
        self.rates.add(row for row in records if row[0] >= self._ready_at)

    def configure(self, env):
        from framekite.diagnostics.frame_trace import FrameTrace
        from framekite.diagnostics.proof_capture import ProofCapture
        for key in ("LF_FG_TRACE","LF_SHOW_PROOF","LF_SHOW_PROOF_AFTER"):
            env.pop(key,None)
        self.reset_rates()
        self.game_error = None
        self.failures = []
        for name, cls in (("trace",FrameTrace), ("proof",ProofCapture)):
            if name=="proof" and self.native_counter:
                continue
            try:
                resource = cls()
                setattr(self,name,resource)
                resource.configure(env)
                if name=="trace" and "LF_FG_TRACE" not in env:
                    self.failures.append(name)
                    self._release(name)
            except (OSError, ValueError, RuntimeError):
                self.failures.append(name)
                self._release(name)

    def _release(self, name):
        obj = getattr(self,name)
        setattr(self,name,None)
        if obj:
            try:
                obj.close()
            except (OSError, ValueError, RuntimeError):
                pass

    def _read_clocks(self):
        if not (self.game_pid or self.worker_pid) or self.game_error is not None:
            return
        try:
            if self.game_trace is None:
                from framekite.diagnostics.game_present import GamePresent
                pids = tuple(pid for pid in (self.game_pid, self.worker_pid) if pid)
                self.game_trace = GamePresent(*pids)
                self.game_trace.start()
            rows = self.game_trace.drain()
            worker = self.game_trace.drain_output() if self.game_pid and self.worker_pid else ()
            now = time.monotonic()
            if self._ready_at is not None:
                if self.game_pid:
                    self.rates.add_game(rows, self._ready_at, now)
                if self.worker_pid:
                    self.presenter.add_game(worker if self.game_pid else rows, self._ready_at, now)
        except (AttributeError, OSError, ValueError, RuntimeError) as err:
            self.game_error = getattr(err, "winerror", None) or -1
            self._release("game_trace")

    def _fast_sample(self, now):
        """Fast FPS only. Low and diagnostic frame pairs keep their original clocks."""
        game = self.rates._game_stream(now)
        worker = self.presenter._game_stream(now)
        if not worker or now-worker[-1] > .40 or not same_output(worker,self.rates.output):
            return None
        base = FrameRates.current(game) if game and now-game[-1] <= .4 else None
        return dict(fps=FrameRates.current(worker), base=base, stamp=worker[-1],
                    base_stamp=game[-1] if base is not None else None)

    def tick(self, meter, now):
        records = ()
        if not (meter.mapped and meter.source and meter.signed_sdk):
            return
        while self.failures:
            meter.report("unavailable", feature=self.failures.pop())
        if self.trace and now >= self.next_emit:
            self.next_emit = now+.25
            try:
                records = self.trace.drain()
            except (OSError, ValueError, RuntimeError):
                self._release("trace")
                meter.report("unavailable",feature="trace")
                records = []
            if not self.metrics_enabled:
                self._release("game_trace")
                if self.trace_active:
                    self.reset_rates()
                    meter.report("rates", **self.rates.sample())
            elif records:
                # Only the displayed metrics are segmented. Keep every Present
                # for diagnostics, including the warm-up and switch interval.
                self._add_rates(records)
                self.trace_active = True
        # Poll the two filtered DXGI queues independently of the native trace.
        # Changing the latter's cadence also changes smart pacing and recording.
        if self.metrics_enabled and self.trace and (now >= self.next_fast or records):
            self._read_clocks()
            sample_time = time.monotonic()
            instant = self._fast_sample(sample_time) if self.worker_pid else None
            if records:
                rates = self.rates.hud_sample(sample_time)
                if self.worker_pid and self.rates.output:
                    rates["stamp"] = self.rates.output[-1]
                    game = self.rates._game_stream(sample_time)
                    if game:
                        rates["base_stamp"] = game[-1]
                    elif rates["base_source"] == "capture":
                        rates["base_stamp"] = self.rates.capture[-1]
                    elif self.rates.real:
                        rates["base_stamp"] = self.rates.real[-1]
                if instant:
                    rates["dxgi_fps"] = instant["fps"]
                if self.game_error is not None:
                    rates["game_error"] = self.game_error
                meter.report("rates", frames=records, **rates)
            if now >= self.next_fast:
                self.next_fast = now + FAST_PERIOD
                if instant and instant != self.last_fast:
                    meter.report("instant", **instant)
                self.last_fast = instant
        try:
            self._pictures(meter,now)
        except (OSError, ValueError, RuntimeError):
            self._release("proof")
            self.batch = None
            meter.report("unavailable", feature="proof")
        # Smart pacing must still see real timing when HUD and logging are off.
        return records

    def _pictures(self, meter, now):
        while not self.requests.empty():
            request = self.requests.get_nowait()
            if request is None:
                if self.batch:
                    self.batch["discard"] = True
                continue
            token, deadline = request
            if not self.proof or self.batch or now+.8 >= deadline:
                meter.report("unavailable",feature="proof")
                continue
            # Some adaptive/guard intervals contain no generated frames. Keep
            # a real picture useful even if no synthetic frame is available.
            kind = "real" if meter.generated == 0 or meter.last_generated == 0 else "generated"
            self.batch = dict(token=token,kind=kind,start=now,deadline=deadline,discard=False)
            self.proof.request(kind)
        if not self.batch:
            return
        shot = self.batch
        pixels = self.proof.poll()
        if now >= shot["deadline"] and not shot["discard"]:
            # An outstanding .go cannot be replaced. Discard late results.
            shot["discard"] = True
            meter.report("unavailable",feature="proof")
        if pixels is None:
            return
        self.batch = None
        if shot["discard"]:
            return
        meter.report("picture", token=shot["token"], frame_kind=shot["kind"], jpeg=pixels,
                     requested=shot["start"], completed=time.monotonic())
        if shot["kind"] == "generated" and time.monotonic()+.8 < shot["deadline"]:
            self.proof.request("real")
            self.batch = dict(shot,kind="real",start=time.monotonic())

    def close(self):
        self._release("game_trace")
        self.batch = None
        while not self.requests.empty():
            self.requests.get_nowait()
        self._release("trace")
        self._release("proof")
