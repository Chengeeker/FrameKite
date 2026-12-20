"""Read Super Motion 1.1.5 Present samples from a private, local byte stream."""
from collections import deque
import math
import secrets
import threading
import _winapi as win


_PIPE_REJECT_REMOTE_CLIENTS = 8
_MAX_LINE = 512


class Present(tuple):
    """Keep the three public HUD values. Extra timing stays in memory only."""
    def __new__(cls, t, generated, source, sequence, ready, content):
        sample = tuple.__new__(cls, (t, generated, source))
        sample.sequence = sequence
        sample.ready = ready
        sample.content = content
        return sample


def _listener(name, first=False):
    flags = win.PIPE_ACCESS_INBOUND | win.FILE_FLAG_OVERLAPPED
    if first:
        flags |= win.FILE_FLAG_FIRST_PIPE_INSTANCE
    return win.CreateNamedPipe(name, flags, _PIPE_REJECT_REMOTE_CLIENTS, 2, 0, 256 * 1024, 0, 0)


def _parse(line):
    # t,generated,content,sequence,ready,source,code,id,shown_id,shown_at,phase,pair_code
    if len(line) > _MAX_LINE:
        return None
    fields = line.split(b",")
    if len(fields) != 12 or fields[1] not in (b"0", b"1"):
        return None
    try:
        t, source = float(fields[0]), float(fields[5])
    except ValueError:
        return None
    if t > 0 and source >= 0 and math.isfinite(t) and math.isfinite(source):
        made = fields[1] == b"1"
        # The optional pair fields must never decide which Presents count.
        try:
            seq, ready, content = int(fields[3]), float(fields[4]), float(fields[2])
            if 0 <= seq < 2**64 and 0 < ready <= t and 0 < content <= t:
                return Present(t, made, source, seq, ready, content)
        except ValueError:
            pass
        return t, made, source


class FrameTrace:
    """One worker's trace. No raw CSV is persisted, even if the consumer stalls."""

    def __init__(self):
        self._frames = deque(maxlen=8192)
        self._lock = threading.Lock()
        self._thread = None
        self._pending = None
        self._closed = False
        self._name = None

    def configure(self, env: dict):
        for key in tuple(env):
            if key.upper() == "LF_FG_TRACE":
                del env[key]
        if self._closed:
            return
        if self._thread is None:
            pipes = deque()
            try:
                self._name = r"\\.\pipe\GenshinMFG-" + secrets.token_hex(16)
                # The presenter calls fopen_s only once. Keep a second listener
                # ready while the previous presenter disconnects on a hot change.
                pipes.append(_listener(self._name, first=True))
                pipes.append(_listener(self._name))
                thread = threading.Thread(target=self._serve, args=(pipes,),
                                          name="DLSS-G trace", daemon=True)
                thread.start()
                self._thread = thread
            except (OSError, RuntimeError):
                for pipe in pipes:
                    win.CloseHandle(pipe)
                return
        env["LF_FG_TRACE"] = self._name

    def drain(self) -> list[tuple[float, bool, float]]:
        """Return (post-Present QPC seconds, synthetic, source seconds) once."""
        with self._lock:
            frames = list(self._frames)
            self._frames.clear()
        return frames

    def _wait(self, operation):
        # Register before waiting so close() can cancel both Connect and Read,
        # including an operation issued just as the worker stops.
        with self._lock:
            if self._closed:
                operation.cancel()
            self._pending = operation
        try:
            return operation.GetOverlappedResult(True)[1] == 0
        finally:
            with self._lock:
                self._pending = None

    def _read(self, pipe):
        tail = b""
        while not self._closed:
            op, _ = win.ReadFile(pipe, 16384, overlapped=True)
            if not self._wait(op):
                return
            data = op.getbuffer()
            if not data:
                return
            lines = (tail + data).split(b"\n")
            # Retain one byte past the limit to reject the entire invalid row.
            tail = lines.pop()[:_MAX_LINE+1]
            samples = [sample for line in lines if (sample := _parse(line))]
            with self._lock:
                self._frames.extend(samples)

    def _serve(self, pipes):
        # One reader drains the old presenter's final buffered writes before
        # accepting the next one. Separate readers can reorder adjacent batches.
        try:
            while not self._closed:
                pipe = pipes[0]
                try:
                    if not self._wait(win.ConnectNamedPipe(pipe, overlapped=True)):
                        break
                except OSError as exc:
                    # A short-lived producer may have already closed its end.
                    # ERROR_NO_DATA can still leave complete rows in the pipe.
                    if exc.winerror not in (232, win.ERROR_PIPE_CONNECTED):
                        break
                try:
                    self._read(pipe)
                except OSError as exc:
                    if exc.winerror not in (win.ERROR_BROKEN_PIPE, 232):
                        break
                win.CloseHandle(pipes.popleft())
                if not self._closed:
                    pipes.append(_listener(self._name))
        except OSError:
            pass  # Optional diagnostics. Close the stream even on failure.
        finally:
            for pipe in pipes:
                win.CloseHandle(pipe)

    def close(self):
        with self._lock:
            self._closed = True
            if self._pending is not None:
                try:
                    self._pending.cancel()
                except OSError:
                    pass  # Already completed or disconnected.
        if self._thread is not None:
            self._thread.join(timeout=.5)
