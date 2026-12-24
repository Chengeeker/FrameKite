"""Bounded in-memory diagnostics. No desktop captures, window titles or raw log lines."""
from collections import deque
from datetime import datetime
import re
import time

from framekite.diagnostics.pair_timing import PairTracker, summarize

FIELDS = {
    "device": ("gpu",),
    "alternative_active": ("name","source_pid","worker_pid","width","height","scaled_width","scaled_height"),
    "alternative_paused": (),
    "verified": ("source_pid","worker_pid","settings","overlay_loaded","geometry",
                 "width","height","scaled_width","scaled_height","screen_width","screen_height"),
    "source": ("width","height"),
    "generation_size": ("width","height"),
    "resizing": ("reason","requested"),
    "sent": ("settings",),
    "stats": ("real","generated","input_fps","output_fps","multiplier"),
    "rates": ("base","base_low","fps","low","base_source","capture_low","present_low","game_error","dxgi_fps"),
    "latency": ("avg_ms","p95_ms","frames","present_ms"),
    "pacing": ("delay_ms","late","pairs","skipped","dropped"),
    "guard": ("protected","pairs"),
    "capture_counts": ("callbacks","frames","callback","loop","taken"),
    "capture_probe": ("expected","seen","different","confirmed"),
    "capture_control": ("relaxed","hint","reason"),
    "motion_unavailable": ("code",),
    "turn": ("active","multiplier"),
    "stabilizer": ("active","reason"),
    "rates_reset": (),
    "overlay": ("loaded",),
    "desktop_overlay": ("state",),
    "framecap_applied": ("fps",),
    "framecap_failed": ("message",),
    "fg_skipped": ("reason",),
    "scale_skipped": ("reason",),
    "scale_restored": (),
    "selection": ("result",),
    "warning": ("message",),
    "unavailable": ("feature",),
    "mark": ("pictures_requested",),
}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class SessionRecord:
    def __init__(self, settings, refresh, demo):
        self.started = time.monotonic()
        self.start_time = now_iso()
        self.events = deque(maxlen=3800)
        self.intervals = deque(maxlen=48000)
        self.stages = deque(maxlen=self.intervals.maxlen)
        self.last_present = None
        self.pair_tracker = PairTracker()
        self.settings = settings.copy()
        self.refresh = refresh
        self.demo = bool(demo)
        self.gpu = None
        self.source = self.geometry = self.overlay = self.selection = None
        self.seen = False
        self.pending = None
        self.pictures = []
        self.images = {}

    def seconds(self, stamp=None):
        return round((stamp if stamp is not None else time.monotonic())-self.started, 3)

    def accept(self, data):
        kind = data["type"]
        if kind == "picture":
            if (self.pending and self.pending["pictures_requested"] and
                    self.pending["token"] == data["token"] and len(self.images)<2):
                name = f"frame-{len(self.images):04d}.jpg"
                self.images[name] = data["jpeg"]
                self.pictures.append(dict(file=name,kind=data["frame_kind"],
                    requested=self.seconds(data["requested"]),completed=self.seconds(data["completed"])))
            return
        if kind not in FIELDS:
            return
        safe = {k:data[k] for k in FIELDS[kind] if k in data}
        if kind=="device":
            self.gpu = safe.get("gpu")
        if kind in ("sent","verified") and "settings" in safe:
            self.settings = safe["settings"].copy()
        if kind=="source":
            self.source = safe
            self.seen = True
        if kind=="alternative_active":
            self.source = {k:safe[k] for k in ("width","height") if k in safe}
            self.seen = True
        if kind=="alternative_paused":
            self.last_present = None
            self.pair_tracker = PairTracker()
        if kind=="verified":
            self.geometry = safe.get("geometry")
            self.overlay = safe.get("overlay_loaded")
        if kind=="resizing":
            self.selection = self.geometry = self.overlay = self.source = None
            self.last_present = None
        if kind in ("resizing","rates_reset","sent"):
            self.pair_tracker = PairTracker()
        if kind=="rates":
            # Align each batch to its arrival for navigation only. Preserve
            # exact QPC deltas rather than treating pipe reads as frame times.
            batch = data.get("frames",())
            if batch:
                received = self.seconds()
                latest = batch[-1][0]
                pairs = []
                for row in batch:
                    t,generated,_ = row
                    self.stages.append(None)
                    if pair := self.pair_tracker.push(row):
                        pairs.append(pair)
                        # Once the closing real frame confirms the sequence,
                        # annotate its first generated interval across reads.
                        if pair.arrival is not None and pair.count < len(self.stages):
                            self.stages[-pair.count-1] = (round(pair.span*1e6),round(pair.arrival*1e6))
                    us = round((t-self.last_present)*1e6) if self.last_present and t>self.last_present else 0
                    self.intervals.append((round(received+t-latest,3), us, int(generated)))
                    self.last_present = t
                if pairs and (timing := summarize(pairs)):
                    safe["pair_timing"] = timing
            else:
                self.pair_tracker = PairTracker()
                self.last_present = None
        if kind=="overlay":
            self.overlay = safe["loaded"]
        if kind=="selection":
            self.selection = safe["result"]
        self.events.append(dict(sec=self.seconds(),type=kind,**safe))

    def mark(self, pictures):
        if self.pending:
            return None
        token = time.monotonic_ns()
        self.pending = dict(token=token, sec=self.seconds(), at=now_iso(), pictures_requested=pictures)
        self.accept(dict(type="mark",pictures_requested=pictures))
        return token

    def cancel_pictures(self):
        self.pictures.clear()
        self.images.clear()
        if self.pending:
            self.pending["pictures_requested"] = False

    def take(self, kind, error=""):
        """Return a self-contained immutable-by-convention snapshot for background save."""
        end = self.seconds()
        marker = self.pending if kind=="mark" else None
        start = max(0,(marker["sec"]-60) if marker else end-300)
        report = dict(type=kind,created=marker["at"] if marker else now_iso(),
                      session_started=self.start_time, duration=round(end-start,3),
                      window_start=start, window_end=end, test=self.demo,
                      gpu=self.gpu,refresh_hz=self.refresh,settings=self.settings.copy(),
                      source=self.source,geometry=self.geometry,overlay_loaded=self.overlay,
                      last_target=self.selection,events=[e for e in self.events if e["sec"]>=start],
                      pictures=[], low_window_seconds=30,
                      metric="Output Present; base_source: game=DXGI Present start, capture=WGC, "
                             "present=external real-only; reciprocal of slowest 1% mean")
        if error:
            # Engine/system exceptions can contain an absolute path. Never archive it.
            report["error"] = re.split(r"[a-zA-Z]:[\\/]|\\\\|\n",error)[0][:180]
        images = {}
        if marker:
            report["frame_columns"] = ["approx_sec","present_delta_us","generated"]
            frames, stages = [], []
            for row, timing in zip(self.intervals,self.stages):
                if row[0]>=start:
                    if timing and abs(row[0]-marker["sec"])<=5:
                        stages.append((len(frames),*timing))
                    frames.append(row)
            report["frames"] = frames
            if stages:
                report["first_stage_columns"] = ["frame_index","source_span_us","enqueue_from_real_us"]
                report["first_stages"] = stages
            report["marker_seconds"] = marker["sec"]
            report["pictures_requested"] = marker["pictures_requested"]
            report["pictures"], self.pictures = self.pictures,[]
            images,self.images = self.images,{}
            self.pending = None
        return report,images
