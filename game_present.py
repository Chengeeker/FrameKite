"""In-memory DXGI Present clocks for the verified target and our own presenter.

Uses the Windows 11 real-time consumer API. If ETW is unavailable (including
access denied) the controller keeps working without requesting elevation.
No provider outside Microsoft-Windows-DXGI and no file logger are enabled.
"""
from collections import deque
import ctypes as c
import threading
from uuid import UUID

U16, U32, U64 = c.c_uint16, c.c_uint32, c.c_uint64
PTR = c.c_void_p
GUID = c.c_ubyte * 16
DXGI = UUID("ca11c036-0102-4a2d-a6ad-f03cfed5d3c9").bytes_le
PRESENT_START = 42
PRESENT_STOP = 43
DXGI_PRESENT_TEST = 1
# DXGI_STATUS_OCCLUDED, NO_DESKTOP_ACCESS, MODE_CHANGE_IN_PROGRESS.
NOT_PRESENTED = (0x087A0001, 0x087A0005, 0x087A0008)


# evntrace.h, evntprov.h and evntcons.h. Buffers are owned by the session.
class _Properties(c.Structure):
    _fields_ = [
        ("size", U32), ("provider", U32), ("context", U64), ("timestamp", U64),
        ("guid", GUID), ("clock", U32), ("flags", U32),
        ("buffer_kb", U32), ("minimum", U32), ("maximum", U32), ("max_file", U32),
        ("mode", U32), ("flush", U32), ("enable", U32), ("age", U32),
        ("buffers", U32), ("free", U32), ("lost", U32), ("written", U32),
        ("log_lost", U32), ("realtime_lost", U32), ("thread", PTR),
        ("file_offset", U32), ("name_offset", U32), ("name", c.c_wchar * 1024)
    ]


class _Filter(c.Structure):
    _fields_ = [("data", U64), ("size", U32), ("type", U32)]


class _Enable(c.Structure):
    _fields_ = [("version", U32), ("properties", U32), ("control", U32),
                ("source_id", GUID), ("filters", c.POINTER(_Filter)), ("count", U32)]


class _Event(c.Structure):
    _fields_ = [
        ("size", U16), ("type", U16), ("flags", U16), ("property", U16),
        ("tid", U32), ("pid", U32), ("qpc", U64), ("provider", GUID),
        ("id", U16), ("version", c.c_ubyte), ("channel", c.c_ubyte),
        ("level", c.c_ubyte), ("opcode", c.c_ubyte), ("task", U16), ("keyword", U64),
        ("cpu", U64), ("activity", GUID), ("processor", U32),
        ("extended_count", U16), ("length", U16), ("extended", PTR), ("data", PTR),
        ("user", PTR)
    ]


_Callback = c.WINFUNCTYPE(None, c.POINTER(_Event))


class _Options(c.Structure):
    _fields_ = [("mode", U32), ("event", _Callback), ("context", PTR),
                ("buffer", PTR), ("buffer_context", PTR)]


def _function(dll, name, result, *args):
    func = getattr(dll, name)
    func.argtypes = args
    func.restype = result
    return func


def _check(status):
    if status:
        raise c.WinError(status)


class GamePresent:
    """Only retain QPC seconds and the swap chain key, never the event payload."""
    def __init__(self, pid, worker_pid=None):
        targets = (pid,) if worker_pid is None else (pid, worker_pid)
        if (any(type(p) is not int or not 0 < p <= 0xffffffff for p in targets)
                or pid == worker_pid or c.sizeof(PTR) != 8):
            raise ValueError("DXGI 采样需要有效的进程和 64 位运行环境。")
        self.pid = pid
        self._pids = targets
        self._pending = {}
        self._queue = deque(maxlen=8192)
        self._worker = deque(maxlen=8192)
        self._lock = threading.Lock()
        self._id = U64()
        self._reader = None
        self._thread = None
        self._props = _Properties()

    def _receive(self, pointer):
        rec = pointer.contents
        if (rec.pid not in self._pids or rec.id not in (PRESENT_START,PRESENT_STOP)
                or bytes(rec.provider) != DXGI):
            return
        # Correlate only within one PID and thread. A lost event must not
        # cause the next Stop to accept a different Start, including TEST.
        key = rec.pid, rec.tid
        pending = self._pending.pop(key, None)
        if rec.version != 0 or rec.flags & 0x20 or not rec.data or not rec.qpc:
            return
        if rec.id == PRESENT_START:
            if rec.opcode != 1 or rec.length < 12 or U32.from_address(rec.data + 8).value & DXGI_PRESENT_TEST:
                return
            chain = U64.from_address(rec.data).value
            if chain:
                if len(self._pending) >= 128:
                    self._pending.clear()
                self._pending[key] = (rec.qpc, chain)
            return
        if not pending or rec.opcode != 2 or rec.length < 4 or pending[0] > rec.qpc:
            return
        status = U32.from_address(rec.data).value
        if status & 0x80000000 or status in NOT_PRESENTED:
            return
        # Count at call entry like MsBetweenPresents, only after success.
        with self._lock:
            dest = self._queue if rec.pid == self.pid else self._worker
            dest.append((pending[0] / self._frequency, pending[1]))

    def start(self):
        api = c.WinDLL("advapi32", use_last_error=True)
        realtime = c.WinDLL("sechost", use_last_error=True)
        name = "GenshinDLSS.GamePresent"
        begin = _function(api, "StartTraceW", U32, PTR, c.c_wchar_p, PTR)
        enable = _function(api, "EnableTraceEx2", U32, U64, PTR, U32, c.c_ubyte,
                           U64, U64, U32, PTR)
        self._control = _function(api, "ControlTraceW", U32, U64, c.c_wchar_p, PTR, U32)
        self._close = _function(api, "CloseTrace", U32, U64)
        consume = _function(api, "ProcessTrace", U32, PTR, U32, PTR, PTR)
        open_rt = _function(realtime, "OpenTraceFromRealTimeLogger", U64, c.c_wchar_p, PTR, PTR)
        freq = U64()
        if not c.windll.kernel32.QueryPerformanceFrequency(c.byref(freq)) or not freq.value:
            raise OSError("QPC unavailable")
        self._frequency = freq.value
        props = self._props
        props.size, props.name_offset = c.sizeof(props), _Properties.name.offset
        props.clock, props.flags = 1, 0x20000  # QPC, WNODE_FLAG_TRACED_GUID
        props.mode = 0x100 | 0x10000000  # real-time, shared buffers across CPUs
        props.buffer_kb, props.minimum, props.maximum, props.flush = 4, 3, 12, 1
        self._options = _Options(1, _Callback(self._receive))  # raw timestamps
        session = U64()
        # Never take over or stop an existing logger, including on name conflict.
        _check(begin(c.byref(session), name, c.byref(props)))
        self._id = session
        try:
            pid = (U32 * len(self._pids))(*self._pids)
            events = (U16 * 4)(1, 2, PRESENT_START, PRESENT_STOP)
            filters = (_Filter * 2)(
                _Filter(c.addressof(pid), c.sizeof(pid), 0x80000004),
                _Filter(c.addressof(events), c.sizeof(events), 0x80000200))
            params = _Enable(version=2, filters=filters, count=2)
            guid = GUID.from_buffer_copy(DXGI)
            _check(enable(session, c.byref(guid), 1, 5, 2, 0, 1000, c.byref(params)))
            handle = open_rt(name, c.byref(self._options), None)
            if handle in (0, U64(-1).value):
                raise c.WinError(c.get_last_error())
            self._reader = U64(handle)
            self._thread = threading.Thread(target=consume,
                args=(c.byref(self._reader), 1, None, None), daemon=True, name="Game DXGI")
            self._thread.start()
        except BaseException:
            self.close()
            raise

    def drain(self):
        with self._lock:
            rows = list(self._queue)
            self._queue.clear()
        return rows

    def drain_output(self):
        with self._lock:
            rows = list(self._worker)
            self._worker.clear()
            return rows

    def close(self):
        if self._id.value:
            self._control(self._id, None, c.byref(self._props), 1)  # STOP our handle only
            self._id = U64()
        if self._reader is not None:
            self._close(self._reader)
            self._reader = None
        if self._thread and self._thread.ident is not None:
            self._thread.join(timeout=2)
        self._thread = None
