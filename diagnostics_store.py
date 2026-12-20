"""Local diagnostic archives. Only this controller's bounded ZIP format is accepted."""
import json
import os
from pathlib import Path
import re
import secrets
import stat
import struct
from tempfile import NamedTemporaryFile
from threading import RLock
import time
import zipfile


_ROOT = Path(__file__).absolute().parent / ".local" / "diagnostics"
_FORMAT = "genshin-dlss-diagnostics-v1"
_NAME = re.compile(r"dlss-([0-9]{20})-[0-9a-f]{16}\.zip")
_FRAME = re.compile(r"frame-[0-9]{4}\.jpg")
_REPORT_LIMIT = 4 * 1024**2
_PACKAGE_LIMIT = 200 * 1024**2
_VIDEO = "replay.mp4"
_VIDEO_LIMIT = 192 * 1024**2
_MP4_BRAND = re.compile(rb"isom|iso[1-9]|mp4[12]|M4V |avc1|hvc1|hev1|av01|dash")
_LOCK = RLock()  # Also serialize different stores using the same directory.


def _linked(info):
    return (stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _file(path):
    info = path.lstat()
    if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("诊断包必须是未链接的普通文件。")
    if not 22 <= info.st_size <= _PACKAGE_LIMIT:
        raise ValueError("诊断包大小无效。")
    return info


def _revision(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def _encode(report):
    if not isinstance(report, dict) or report.get("format", _FORMAT) != _FORMAT:
        raise ValueError("诊断报告格式无效。")
    try:
        raw = json.dumps({**report, "format": _FORMAT}, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, RecursionError) as exc:
        raise ValueError("诊断报告无法序列化。") from exc
    if len(raw) > _REPORT_LIMIT:
        raise ValueError("诊断报告过大。")
    return raw


def _check_video(header, size):
    # The recorder produces an ordinary 32-bit ftyp box first. This identifies
    # the container only; the player still has to validate and decode its streams.
    box = int.from_bytes(header[:4], "big")
    if (not 16 <= size <= _VIDEO_LIMIT or len(header) < 16 or header[4:8] != b"ftyp"
            or not 16 <= box <= min(4096, size) or box % 4 or not _MP4_BRAND.fullmatch(header[8:12])):
        raise ValueError("回放文件过大或 MP4 文件头无效。")


def _inspect(path, info, *, cached=False, load_video=False):
    # Check the directory bounds before ZipFile allocates its entry list. No ZIP64,
    # compression, extraction, or paths inside the archive are needed for media.
    tag = path.name.encode("ascii")
    with path.open("rb") as file:
        if not os.path.samestat(os.fstat(file.fileno()), info) or info.st_size < 42 + len(tag):
            raise ValueError("诊断包已更换或不完整。")
        file.seek(-42 - len(tag), os.SEEK_END)
        tail = file.read(42 + len(tag))
        if len(tail) != 42 + len(tag):
            raise ValueError("诊断包已更换或不完整。")
        sig, disk, start, entries, total, size, offset, length = struct.unpack_from("<4s4H2IH", tail, 20)
        if (tail.startswith(b"PK\x06\x07") or sig != b"PK\x05\x06" or disk or start
                or not 1 <= entries == total <= 10002 or size > 60 * total
                or offset + size + 22 + length != info.st_size or tail[42:] != tag or length != len(tag)):
            raise ValueError("诊断包标识或目录无效。")
        try:
            with zipfile.ZipFile(file) as archive:
                members = archive.infolist()
                if (len(members) != total or len(set(archive.namelist())) != total
                        or members[0].filename != "report.json" or members[0].file_size > _REPORT_LIMIT
                        or sum(30 + len(item.filename) + item.file_size for item in members) != offset):
                    raise ValueError("诊断包内容无效。")
                for index, item in enumerate(members):
                    if (item.flag_bits or item.extra or item.comment or item.compress_type != zipfile.ZIP_STORED
                            or item.file_size != item.compress_size or not item.file_size
                            or item.filename != item.orig_filename or item.external_attr != 0o600 << 16
                            or (index and not _FRAME.fullmatch(item.filename)
                                and not (item.filename == _VIDEO and index == total-1
                                         and item.file_size <= _VIDEO_LIMIT))):
                        raise ValueError("诊断包成员无效。")
                raw = archive.read("report.json")
                report = json.loads(raw.decode("utf-8"))
                if _encode(report) != raw:
                    raise ValueError("诊断包未通过校验。")
                # A first scan verifies CRCs in bounded chunks. Never stream the
                # entire replay twice for a preview or cache its bytes in memory.
                video = None
                for item in members[1:]:
                    replay = item.filename == _VIDEO
                    if cached and not replay:
                        continue
                    with archive.open(item) as member:
                        if replay:
                            _check_video(member.read(16), item.file_size)
                        if not cached and not (replay and load_video):
                            while member.read(1024**2):
                                pass
                    if replay and load_video:
                        video = archive.read(item)  # Checks CRC even on a cache hit.
                return report, video
        except (zipfile.BadZipFile, RuntimeError, EOFError, struct.error) as exc:
            raise ValueError("无法读取诊断包。") from exc


class DiagnosticStore:
    def __init__(self, root=None, max_records=20, max_bytes=200 * 1024**2):
        if any(type(v) is not int or v < 1 for v in (max_records, max_bytes)):
            raise ValueError("诊断包数量和容量限制必须是正整数。")
        directory = _ROOT if root is None else Path(root)
        if ".." in directory.parts:
            raise ValueError("诊断目录路径无效。")
        self.root = directory.absolute()
        self.max_records, self.max_bytes = max_records, max_bytes
        self._verified = {}

    def _directory(self, create=False):
        for directory in (*reversed(self.root.parents), self.root):
            try:
                info = directory.lstat()
            except FileNotFoundError:
                if not create:
                    return False
                directory.mkdir(exist_ok=True)
                info = directory.lstat()
            if _linked(info) or not stat.S_ISDIR(info.st_mode):
                raise ValueError("诊断目录不允许使用链接或重解析点。")
        return True

    def _record(self, path):
        try:
            path = Path(path)
        except TypeError as exc:
            raise ValueError("诊断包路径无效。") from exc
        if (".." in path.parts or path.absolute().parent != self.root
                or not _NAME.fullmatch(path.name) or not self._directory()):
            raise ValueError("不属于本工具的诊断包。")
        return self.root / path.name

    def save(self, report: dict, frames: dict[str, bytes] | None = None,
             video: bytes | None = None) -> Path:
        raw = _encode(report)
        if _encode(json.loads(raw)) != raw:
            raise ValueError("诊断报告字段重复或无法还原。")
        if frames is not None and not isinstance(frames, dict):
            raise ValueError("诊断帧列表无效。")
        frames = dict(frames or {})
        for name, data in frames.items():
            if not isinstance(name, str) or not _FRAME.fullmatch(name) or not isinstance(data, bytes) or not data:
                raise ValueError("诊断帧名称或内容无效。")
        if video is not None:
            if not isinstance(video, bytes):
                raise ValueError("回放视频必须为 MP4 字节数据。")
            _check_video(video[:16], len(video))
            frames[_VIDEO] = video
        limit = min(self.max_bytes, _PACKAGE_LIMIT)
        if len(raw) + sum(map(len, frames.values())) > limit:
            raise ValueError("单个诊断包超出容量限制。")
        with _LOCK:
            self._directory(create=True)
            records = self.list_records()
            stamp = time.time_ns()
            if records:
                stamp = max(stamp, int(_NAME.fullmatch(records[0].name)[1]) + 1)
            path = self.root / f"dlss-{stamp:020d}-{secrets.token_hex(8)}.zip"
            temp = NamedTemporaryFile(dir=self.root, prefix=".diagnostic-", delete=False)
            staged = Path(temp.name)
            identity = None
            try:
                with temp:
                    identity = os.fstat(temp.fileno())
                    with zipfile.ZipFile(temp, "w", allowZip64=False) as archive:
                        archive.comment = path.name.encode("ascii")
                        archive.writestr("report.json", raw)
                        for name, data in frames.items():
                            archive.writestr(name, data)
                    if temp.tell() > limit:
                        raise ValueError("单个诊断包超出容量限制。")
                    temp.flush()
                    os.fsync(temp.fileno())
                # Never replace an existing file, including a foreign name collision.
                if not os.path.samestat(_file(staged), identity):
                    raise ValueError("临时诊断包已更换。")
                if os.name == "nt":
                    staged.rename(path)
                else:
                    os.link(staged, path)
            finally:
                try:
                    if identity is not None and os.path.samestat(staged.lstat(), identity):
                        staged.unlink()
                except FileNotFoundError:
                    pass
            self._trim([path, *records])
            return path

    def list_records(self) -> list[Path]:
        with _LOCK:
            if not self._directory():
                return []
            records = {}
            for path in self.root.iterdir():
                if _NAME.fullmatch(path.name):
                    try:
                        info = _file(path)
                        revision = _revision(info)
                        # Cache verified revisions only. Deletion always rechecks all CRCs.
                        if self._verified.get(path) != revision:
                            _inspect(path, info)
                    except (ValueError, OSError):
                        continue
                    records[path] = revision
            self._verified = records
            return sorted(records, reverse=True)

    def _read(self, path, load_video):
        with _LOCK:
            path = self._record(path)
            info = _file(path)
            revision = _revision(info)
            result = _inspect(path, info, cached=self._verified.get(path) == revision,
                              load_video=load_video)
            self._verified[path] = revision
            return result

    def read(self, path) -> dict:
        return self._read(path, False)[0]

    def video(self, path) -> bytes | None:
        return self._read(path, True)[1]

    def delete(self, path):
        with _LOCK:
            path = self._record(path)
            info = _file(path)
            _inspect(path, info)
            if _revision(info) != _revision(_file(path)):
                raise ValueError("诊断包已更换。")
            path.unlink()

    def clear(self):
        with _LOCK:
            for path in self.list_records():
                self.delete(path)

    def _trim(self, records):
        sizes = [_file(path).st_size for path in records]
        total = sum(sizes)
        while len(records) > self.max_records or total > self.max_bytes:
            self.delete(records.pop())
            total -= sizes.pop()

    def prune(self):
        with _LOCK:
            self._trim(self.list_records())
