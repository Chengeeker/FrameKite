"""Guard and pacing hints for a verified external WGC session only.

No changes to game input, the display refresh, or the stream used for HUD Low.
The native helper runs in the panel. Missing or delayed observations fail closed.
"""
from collections import deque
import ctypes as c
from functools import lru_cache
import hashlib
import math
from pathlib import Path
from statistics import median

from profiles import SMART_BUFFER, STEADY_PACING

PROBE = Path(__file__).resolve().parent / ".local" / "guard-probe" / "motion_sensor.dll"
PROBE_HASH = "45b32a64c7142d32011b9d1ae1d36083c42a06d3d1fd817bcd89cd41bb10b75a"


@lru_cache(maxsize=1)
def _library():
    if PROBE.resolve() != PROBE or hashlib.sha256(PROBE.read_bytes()).hexdigest() != PROBE_HASH:
        raise OSError("motion sensor integrity")
    dll = c.CDLL(str(PROBE), winmode=0x800)  # dependencies from System32 only
    dll.StartMotion.argtypes = (c.c_void_p, c.c_uint32)
    dll.StartMotion.restype = c.c_void_p
    dll.MotionStatus.argtypes = dll.MotionError.argtypes = dll.StopMotion.argtypes = (c.c_void_p,)
    dll.MotionStatus.restype = c.c_uint64
    dll.CheckCadence.argtypes = (c.c_void_p,c.c_int)
    dll.CheckCadence.restype = c.c_uint64
    dll.MotionError.restype = c.c_int32
    dll.StopMotion.restype = None
    return dll


class MotionSensor:
    def __init__(self, hwnd, pid):
        self.dll = _library()
        self.handle = self.dll.StartMotion(hwnd,pid)
        if not self.handle:
            raise OSError("motion sensor unavailable")

    def read(self, now):
        packed = self.dll.MotionStatus(self.handle)
        if packed == 3:
            raise OSError(self.dll.MotionError(self.handle),"motion sensor stopped")
        age = now - (packed >> 2) / 1000
        return packed & 3 if -.008 <= age < .055 else 0

    def audit(self, enabled):
        packed=self.dll.CheckCadence(self.handle,int(enabled))
        return (packed>>16)/1000,(packed>>8)&255,packed&255

    def close(self):
        if self.handle:
            self.dll.StopMotion(self.handle)
            self.handle = None


class CapturePacing:
    """Keep changes separate from the panel's requested/persisted options."""
    def __init__(self, hwnd, pid, start):
        self.hwnd, self.pid = hwnd, pid
        self.after = start
        self.frames = deque(maxlen=256)
        self.prev = None
        self.made = False
        self.sensor = None
        self.failed = self.relaxed = False
        self.hint = 0
        self.fast = self.candidate = False
        self.last = self.resume = self.next_probe = self.keep = 0.
        self.reserve_hz = 0
        self.arrivals = deque(maxlen=3)
        self.count = None
        self.motion = 0
        self.check_hz = self.checking = self.confirmed = 0
        self.checked = self.started = self.retry = 0.

    def close(self):
        if self.sensor:
            self.sensor.close()
            self.sensor = None

    def _set(self, worker, meter, guard, *, relax=False, hint=0, reason):
        commands = []
        if self.relaxed != relax:
            commands.append(f"guard={int(guard and not relax)}")
        if self.hint != hint:
            commands.append(f"game_fps={hint}")
        if not commands:
            return
        worker.stdin.write("".join(f"{s}\n" for s in commands))
        worker.stdin.flush()
        self.relaxed, self.hint = relax,hint
        meter.report("capture_control",relaxed=relax,hint=hint,reason=reason)

    def reset(self, now, worker, meter, applied, reason):
        self._set(worker,meter,applied["guard"],reason=reason)
        self.close()
        self.__init__(self.hwnd,self.pid,now)

    def _ingest(self, now, rows):
        for row in rows:
            t, made, src = row
            if t < self.after:
                continue
            if made:
                self.made=True
                continue
            seq = getattr(row,"sequence",None)
            if (seq is None or not math.isfinite(src) or not 0 < src <= t+.008
                    or t-src>.080):
                self.prev=None
                self.made=False
                self.frames.clear()
                continue
            if self.prev:
                old, prior, num = self.prev
                if seq==num+1 and 0 < src-prior <= .040 and 0 < t-old <= .060:
                    self.frames.append((t,src-prior,not self.made,t-src))
                else:
                    self.frames.clear()
            self.prev=(t,src,seq)
            self.made=False
        while self.frames and self.frames[0][0] < now-1.24:
            self.frames.popleft()

    def _cadence(self,now):
        f=self.frames
        self.check_hz=0
        if len(f)<30 or now-f[-1][0]>.38 or f[-1][0]-f[0][0]<.395:
            return False,0
        spans=[r[1] for r in f]
        rate=len(f)/sum(spans)
        lag=median(r[3] for r in f)
        if not 45<=rate<=170 or lag<0 or lag>.024:
            return False,0
        # This is a local time budget, never fed back as a nominal game rate.
        self.reserve_hz=round(rate) if rate>=75 else 0
        omitted=sum(r[2] for r in f)
        if rate>=75 and 2<=omitted<=.55*len(f):
            self.candidate=True
        # The output trace contains only retained real frames. Its frequency
        # can drop well below WGC even without a single mailbox replacement.
        # Use the separate one-second WGC counts only after two confirmations.
        if len(self.arrivals)<2 or now-self.arrivals[-1][0]>1.5:
            return rate>=75,0
        rates=[v for _,v in self.arrivals]
        nominal=round(median(rates))
        if max(rates)-min(rates)>3 or rate>nominal*1.05:
            return rate>=75,0
        if rate<.875*nominal:
            # Two sources can disagree even with no overwritten frames.
            # Confirm actual image changes independently before intervening.
            if now<self.retry:
                return False,0
            if (nominal>=85 and rate>=.45*nominal
                    and (omitted>=2 or self.checking)):
                self.check_hz=nominal
                return True,0
            return rate>=75,0
        if rate<75:
            return False,0
        if self.hint and abs(nominal-self.hint)<=2:
            return True,self.hint
        nearest=round(nominal/5)*5
        return True,nearest if abs(nearest-nominal)<=1 else nominal

    def _stop_check(self,backoff=None):
        if self.checking and self.sensor:
            self.sensor.audit(False)
        if backoff is not None:
            self.retry=backoff+8.
            self.keep=min(self.keep,backoff+.25)
        self.checked=self.started=0.
        self.checking=self.confirmed=0

    def _verify_rate(self,now,meter):
        if not self.checking:
            self.checking=self.check_hz
            self.started=now
        if now-self.started>=1.65 or abs(self.checking-self.check_hz)>2:
            # Hard time budget, including successful checks where the
            # presenter still has not recovered. Never reset it in a burst.
            self._stop_check(now)
            self.fast=False
            return
        stamp,seen,different=self.sensor.audit(True)
        if stamp!=self.checked and self.started<stamp<=now+.008:
            fresh=self.checked and .4<=stamp-self.checked<=.65
            good=(.94*self.checking<=seen<=1.06*self.checking and
                  .93*self.checking<=different<=seen)
            self.confirmed=min(2,(self.confirmed if fresh else 0)+1) if good else 0
            self.checked=stamp
            meter.report("capture_probe",expected=self.checking,seen=seen,
                         different=different,confirmed=self.confirmed==2)
        if now-self.checked>.62:
            self.confirmed=0
        if self.confirmed==2:
            self.candidate=True

    def _count(self,now,count):
        if not count or count is self.count:
            return
        self.count=count
        hz,replaced=count
        if self.arrivals and not .75 <= now-self.arrivals[-1][0] <= 1.25:
            self.arrivals.clear()
        if not 75<=hz<=170 or replaced>max(1,.02*hz):
            self.arrivals.clear()
        elif now-self.after>.55:
            self.arrivals.append((now,hz))

    def update(self,now,rows,worker,meter,applied,turning,foreground):
        if not foreground:
            if self.sensor or self.prev or self.relaxed or self.arrivals or self.hint:
                self.reset(now,worker,meter,applied,"background")
            self.after=now+.33
            return
        if turning.active:
            self._set(worker,meter,applied["guard"],reason="turn")
            self._stop_check()
            self.check_hz=0
            self.prev=None
            self.frames.clear()
            self.arrivals.clear()
            self.made=self.fast=False
            self.reserve_hz=self.motion=0
            self.after=now+.33
            self.resume=now+.45
            # Keep the observer warm through direction reversals. Stop it on
            # lost focus, not in the mouse path where joining can hitch.
            self.keep=now+1.6
            return
        self._count(now,getattr(meter,"capture_count",None))
        hint=self.hint
        if rows:
            self.last=now
            self._ingest(now,rows)
            self.fast,hint=self._cadence(now)
        if now-self.last>.55:
            self.fast=False
        if self.checking and (not self.fast or not self.check_hz):
            # Real-only traces can be 0.77 s apart. A timeout must not
            # restart a full-rate check on every delayed batch.
            self._stop_check(now)
        if not self.fast:
            self._set(worker,meter,applied["guard"],reason="cadence")
            self.motion=self.reserve_hz=0
            if now>self.keep:
                self.candidate=False
                self.close()
            else:
                self.resume=max(self.resume,now+.12)
            return
        self.keep=now+1.6
        watch=((self.candidate or self.check_hz) and applied["guard"] and not self.failed and
               not turning.failed and turning.sensor.hwnd)
        if watch and now>=self.next_probe:
            self.next_probe=now+.004
            try:
                if not self.sensor:
                    self.sensor=MotionSensor(self.hwnd,self.pid)
                    self.resume=now+.16
                self.motion=self.sensor.read(now)
                if self.check_hz:
                    self._verify_rate(now,meter)
                if self.motion==2:
                    self.resume=now+.35
            except (OSError,AttributeError,ValueError) as exc:
                self.failed=True
                self.motion=0
                self.close()
                meter.report("motion_unavailable",code=getattr(exc,"errno",None) or -1)
        # A small mouse displacement arms the veto before a fast movement can
        # release the smart buffer. No fresh motion sample means keep the veto.
        relax=bool(watch and self.motion==1 and now>=self.resume and now>=turning.prearm)
        if self.check_hz:
            relax=bool(relax and self.confirmed==2)
            hint=self.checking if relax else 0
        reason="quiet" if relax else "mouse" if now<turning.prearm else "motion" if self.motion==2 else "observe"
        self._set(worker,meter,applied["guard"],relax=relax,hint=hint,reason=reason)


def enabled(settings):
    return (settings["queue"]==SMART_BUFFER and settings["first_pacing"]==STEADY_PACING
            and settings["fg_enabled"] and not settings["adaptive"]
            and settings["multiplier"]>=3 and not settings["screen_limit"])
