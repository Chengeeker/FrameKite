from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from framekite.diagnostics.diagnostics_store import DiagnosticStore


FRAME = b"\xff\xd8jpeg\xff\xd9"
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isommp42\x00\x00\x00\x0cmdatdata"


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory(dir=Path(__file__).parent)))
        self.root = self.temp / "local" / "diagnostics"
        self.store = DiagnosticStore(self.root)

    def test_round_trip_utf8_and_individual_deletion(self):
        self.assertEqual(self.store.list_records(), [])
        self.assertFalse(self.root.exists())
        report = {"title": "原神", "stats": [1, 2.5, None]}
        first = self.store.save(report)
        second = self.store.save({}, {"frame-0000.jpg": FRAME, "frame-0001.jpg": FRAME})
        self.assertEqual(DiagnosticStore(self.root).list_records(), [second, first])
        self.assertEqual(self.store.read(first), {**report, "format": "genshin-dlss-diagnostics-v1"})
        self.assertNotIn("format", report)
        with zipfile.ZipFile(first) as archive:
            self.assertEqual(archive.namelist(), ["report.json"])
            self.assertIn("原神".encode(), archive.read("report.json"))
        with zipfile.ZipFile(second) as archive:
            self.assertEqual(archive.read("frame-0000.jpg"), FRAME)
            self.assertEqual(archive.read("frame-0001.jpg"), FRAME)
        self.store.delete(first)
        self.assertEqual(list(self.root.iterdir()), [second])

    def test_replay_round_trip_with_and_without_images_and_legacy_records(self):
        report, frames = {"type": "mark"}, {"frame-0000.jpg": FRAME}
        old = self.store.save(report, frames)
        combined = self.store.save(report, frames, MP4)
        standalone = self.store.save(report, video=MP4)
        self.assertEqual(frames, {"frame-0000.jpg": FRAME})
        reopened = DiagnosticStore(self.root)
        self.assertIsNone(reopened.video(old))
        self.assertEqual(reopened.video(standalone), MP4)
        self.assertEqual(reopened.video(combined), MP4)
        self.assertEqual(reopened.read(combined), reopened.read(old))
        self.assertEqual(reopened.list_records(), [standalone, combined, old])
        with zipfile.ZipFile(combined) as archive:
            self.assertEqual(archive.namelist(), ["report.json", "frame-0000.jpg", "replay.mp4"])
            self.assertEqual(archive.getinfo("replay.mp4").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.read("replay.mp4"), MP4)
        reopened.clear()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_replay_rejects_invalid_box_brand_type_and_oversize_input(self):
        for video in (b"", "mp4", bytearray(MP4), MP4[:15], MP4.replace(b"ftyp", b"free"),
                      MP4.replace(b"isom", b"qt  "), MP4.replace(b"isom", b"heic"),
                      *(size.to_bytes(4, "big")+MP4[4:] for size in (0, 1, 8, 19, len(MP4)+4))):
            with self.subTest(video=video), self.assertRaises(ValueError):
                self.store.save({}, video=video)
        with self.assertRaises(ValueError):
            self.store.save({}, {"replay.mp4": MP4})
        with patch("framekite.diagnostics.diagnostics_store._VIDEO_LIMIT", len(MP4)-1), self.assertRaises(ValueError):
            self.store.save({}, video=MP4)
        self.assertFalse(self.root.exists())

    def test_replay_counts_towards_both_package_and_retention_limits(self):
        first = self.store.save({}, video=MP4)
        size = first.stat().st_size
        limited = DiagnosticStore(self.root, max_bytes=size)
        with self.assertRaises(ValueError):
            limited.save({}, video=MP4+b"x")
        self.assertEqual(limited.list_records(), [first])
        with patch("framekite.diagnostics.diagnostics_store._PACKAGE_LIMIT", size), self.assertRaises(ValueError):
            self.store.save({}, video=MP4+b"x")
        new = limited.save({}, video=MP4)
        self.assertEqual(limited.list_records(), [new])
        self.assertFalse(first.exists())
        with patch("framekite.diagnostics.diagnostics_store._VIDEO_LIMIT", len(MP4)-1), self.assertRaises(ValueError):
            limited.video(new)
        self.assertTrue(new.exists())

    def test_invalid_replay_members_are_not_loaded_or_deleted(self):
        for name, video, method in (("replay.mp4", MP4.replace(b"ftyp", b"bad!"), zipfile.ZIP_STORED),
                                    ("../replay.mp4", MP4, zipfile.ZIP_STORED),
                                    ("replay.mp4", MP4, zipfile.ZIP_DEFLATED)):
            path = self.store.save({})
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr(name, video, compress_type=method)
            for action in (self.store.read, self.store.video, self.store.delete):
                with self.assertRaises(ValueError):
                    action(path)
        self.assertEqual(self.store.list_records(), [])
        self.store.clear()
        self.assertEqual(len(list(self.root.iterdir())), 3)

    def test_replay_cache_skips_repeated_scans_but_preview_checks_crc(self):
        video = MP4 + b"x" * 2**20
        path = self.store.save({}, video=video)
        reads = []
        read = zipfile.ZipExtFile.read

        def count(member, n=-1):
            data = read(member, n)
            if member.name == "replay.mp4":
                reads.append(len(data))
            return data

        with patch.object(zipfile.ZipExtFile, "read", count):
            self.assertEqual(self.store.list_records(), [path])
            self.assertEqual(sum(reads), len(video))
            reads.clear()
            self.store.read(path)
            self.store.read(path)
            self.assertLessEqual(sum(reads), 32)
            reads.clear()
            self.assertEqual(self.store.video(path), video)
            self.assertLessEqual(sum(reads), len(video)+16)
        stamp = path.stat()
        path.write_bytes(path.read_bytes().replace(video, video[:-1]+b"y"))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        for action in (self.store.video, self.store.delete):
            with self.assertRaises(ValueError):
                action(path)
        self.assertTrue(path.exists())

    def test_byte_and_count_limits_keep_newest_even_with_identical_clock(self):
        count = DiagnosticStore(self.root, max_records=2)
        with patch("framekite.diagnostics.diagnostics_store.time.time_ns", return_value=123):
            old, middle, new = (count.save({"n": n}) for n in range(3))
        self.assertFalse(old.exists())
        self.assertEqual(count.list_records(), [new, middle])
        size = DiagnosticStore(self.root, max_bytes=new.stat().st_size)
        size.prune()
        self.assertEqual(size.list_records(), [new])
        latest = size.save({"n": 4})
        self.assertEqual(size.list_records(), [latest])
        with self.assertRaises(ValueError):
            size.save({"n": 10})
        self.assertEqual(list(self.root.iterdir()), [latest])

    def test_failed_writes_and_name_collisions_do_not_destroy_existing_files(self):
        good = self.store.save({})
        with patch("framekite.diagnostics.diagnostics_store.os.fsync", side_effect=OSError), self.assertRaises(OSError):
            self.store.save({})
        self.assertEqual(list(self.root.iterdir()), [good])
        with patch("framekite.diagnostics.diagnostics_store.time.time_ns", return_value=9_000_000_000_000_000_000), \
                patch("framekite.diagnostics.diagnostics_store.secrets.token_hex", return_value="a" * 16):
            other = self.root / "dlss-09000000000000000000-aaaaaaaaaaaaaaaa.zip"
            other.write_bytes(b"not mine")
            with self.assertRaises(OSError):
                self.store.save({})
            self.assertEqual(other.read_bytes(), b"not mine")
            self.assertEqual(set(self.root.iterdir()), {good, other})

    def test_invalid_settings_frames_and_reports_are_rejected(self):
        for limit in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                DiagnosticStore(self.root, max_records=limit)
            with self.assertRaises(ValueError):
                DiagnosticStore(self.root, max_bytes=limit)
        for report in ([], {"format": "other"}, {"n": float("inf")}, {"bytes": b"test"}, {1: 2, "1": 3},
                       {"text": "x" * 4 * 1024**2}):
            with self.assertRaises(ValueError):
                self.store.save(report)
        for frames in ([], {"frame-0000.jpg": "jpeg"}, {"frame-0000.jpg": b""},
                       {"../frame-0001.jpg": FRAME}, {"frame-0000.jpg:foo": FRAME},
                       {"frame-0000.jpg\n": FRAME}, {"report.json": FRAME}, {"frame-１２３４.jpg": FRAME}):
            with self.assertRaises(ValueError):
                self.store.save({}, frames)
        self.assertFalse(self.root.exists())

    def test_traversal_and_foreign_archives_are_never_deleted(self):
        first = self.store.save({"x": 1})
        wrong_name = self.store.save({})
        wrong_name.write_bytes(first.read_bytes())
        unrelated = self.store.save({})
        with zipfile.ZipFile(unrelated, "w") as archive:
            archive.comment = unrelated.name.encode()
            archive.writestr("report.json", json.dumps({"format": "foreign"}))
        outside = self.temp / first.name
        outside.write_bytes(first.read_bytes())
        plain = self.root / "notes.txt"
        plain.write_bytes(b"notes")
        for path in (wrong_name, unrelated, outside, plain, self.root / ".." / self.root.name / first.name):
            for method in (self.store.read, self.store.video, self.store.delete):
                with self.assertRaises(ValueError):
                    method(path)
        self.store.clear()
        self.assertTrue(outside.exists())
        self.assertEqual(set(self.root.iterdir()), {plain, wrong_name, unrelated})

    def test_corruption_path_members_and_compressed_data_never_get_extracted_or_pruned(self):
        bad = self.store.save({}, {"frame-0000.jpg": FRAME})
        bad.write_bytes(bad.read_bytes().replace(FRAME, b"-" * len(FRAME)))
        nested = self.store.save({})
        bomb = self.store.save({})
        for path, name, compression in ((nested, "../frame-0000.jpg", zipfile.ZIP_STORED),
                                        (bomb, "frame-0000.jpg", zipfile.ZIP_DEFLATED)):
            with zipfile.ZipFile(path, "w") as archive:
                archive.comment = path.name.encode()
                archive.writestr("report.json", json.dumps({"format": "genshin-dlss-diagnostics-v1"}))
                archive.writestr(name, b"0" * 1024**2, compress_type=compression)
        with patch("zipfile._get_decompressor", side_effect=AssertionError("unexpected decompression")):
            for path in (bomb, nested):
                with self.assertRaises(ValueError):
                    self.store.read(path)
        with self.assertRaises(ValueError):
            self.store.delete(bad)
        DiagnosticStore(self.root, max_bytes=1).prune()
        self.assertEqual(set(self.root.iterdir()), {bad, nested, bomb})
        self.assertEqual(self.store.list_records(), [])

    def test_hard_links_are_excluded_even_if_the_name_and_marker_match(self):
        path = self.store.save({})
        os.link(path, self.temp / path.name)
        with self.assertRaises(ValueError):
            self.store.delete(path)
        self.store.clear()
        self.assertTrue(path.exists())

    def test_symlinks_and_reparse_points_at_file_and_ancestor_are_rejected(self):
        file = self.store.save({})
        self.assertEqual(self.store.list_records(), [file])
        original = Path.lstat

        def lstat(path):
            if path == target:
                return SimpleNamespace(st_mode=mode, st_file_attributes=flags)
            return original(path)

        for target in (file, self.root, self.root.parent):
            for mode, flags in ((stat.S_IFLNK, 0), (original(target).st_mode, stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                with self.subTest(target=target, flags=flags), patch.object(Path, "lstat", lstat):
                    with self.assertRaises(ValueError):
                        self.store.delete(file)
                    if target == file:
                        self.store.clear()
                    else:
                        with self.assertRaises(ValueError):
                            self.store.save({})
        self.assertEqual(list(self.root.iterdir()), [file])

    def test_cached_listing_does_not_bypass_delete_validation(self):
        path = self.store.save({}, {"frame-0000.jpg": FRAME})
        self.assertEqual(self.store.list_records(), [path])
        stamp = path.stat()
        path.write_bytes(path.read_bytes().replace(FRAME, b"-" * len(FRAME)))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaises(ValueError):
            self.store.delete(path)
        self.assertTrue(path.exists())

    def test_concurrent_instances_publish_distinct_complete_packages(self):
        def save(index):
            return DiagnosticStore(self.root).save({"index": index})

        with ThreadPoolExecutor(max_workers=4) as executor:
            saved = list(executor.map(save, range(12)))
        self.assertEqual(len(set(saved)), 12)
        self.assertEqual(set(saved), set(self.store.list_records()))
        self.assertEqual([self.store.read(path)["index"] for path in saved], list(range(12)))


if __name__ == "__main__":
    unittest.main()
