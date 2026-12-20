from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import framekite
from framekite import updates


WEB = "https://github.com/Chengeeker/FrameKite/releases"
ZIP = "FrameKite-Windows-x64.zip"


def release(tag="v0.2.0", **kwargs):
    return {"tag_name": tag, "draft": False, "prerelease": False, "assets": [], **kwargs}


def package(**kwargs):
    return {"name": ZIP, "state": "uploaded", "size": 1000, **kwargs}


def page(rows, link="", status=200):
    response = BytesIO(rows if isinstance(rows, bytes) else json.dumps(rows).encode())
    response.status = status
    response.headers = {"Link": link}
    return response


class UpdateChecks(unittest.TestCase):
    def setUp(self):
        opener = patch.object(updates, "build_opener")
        self.request = opener.start().return_value.open
        self.addCleanup(opener.stop)

    def check(self, *rows, preview=False, installed="0.1.0", build=1):
        self.request.return_value = page(rows)
        return updates.check(preview, installed, build)

    def test_numeric_versions_and_independent_channels(self):
        rows = [release("v1.0.0", draft=True), release("v0.9.9"),
                release("v1.0.0-rc.1", prerelease=True), release("v0.10.0")]
        self.assertEqual(self.check(*rows).version, "0.10.0")
        self.assertEqual(self.check(*rows, preview=True).version, "1.0.0-rc.1")
        self.assertEqual(self.check(rows[2]), updates.Result("暂无正式版"))
        self.assertEqual(self.check(rows[1], preview=True), updates.Result("暂无预发行版"))
        self.assertEqual(self.check(release("v0.9.0", prerelease=True), preview=True).version, "0.9.0")

    def test_numeric_prerelease_and_final_precedence(self):
        rows = [release("v0.2.0-" + v, prerelease=True) for v in ("rc2", "beta.11", "rc.10")]
        self.assertEqual(self.check(*rows, preview=True, installed="0.2.0-rc.9").version, "0.2.0-rc.10")
        self.assertEqual(self.check(*rows, preview=True, installed="0.2.0"), updates.Result("已是最新版本"))
        self.assertEqual(self.check(release(), installed="0.2.0-rc2").version, "0.2.0")

    def test_equal_or_older_build_does_not_offer_download(self):
        for tag in ("v0.2.0", "0.2", "v0.2.0+2", "v0.2.0+1", "v0.1.9+99"):
            with self.subTest(tag=tag):
                self.assertEqual(self.check(release(tag), installed="0.2.0", build=2), updates.Result("已是最新版本"))
        result = self.check(release("v0.2.0+2"), release("v0.2.0+10"), installed="0.2.0", build=9)
        self.assertEqual(result, updates.Result("", "0.2.0", 10, WEB + "/tag/v0.2.0%2B10"))

    def test_only_explicit_same_version_build_is_used(self):
        for row in (release(name="FrameKite 0.2.0（2）"), release(body="## FrameKite v0.2.0 (2)"),
                    release(name="FrameKite 帧鸢 v0.2.0（2） · Windows 便携版"), release(body="版本 FrameKite 0.2.0+2"),
                    release(body="更新\nv0.2.0+2"), release("v0.2.0+2")):
            self.assertEqual(self.check(row).build, 2)
        for notes in ("FrameKite 0.2.0\n（2）", "Other 0.2.0（2）", "FrameKite 0.2.1（2）",
                      "FrameKite 0.2.0（2）\nv0.2.0+3", "FrameKite 0.2.0（2） / FrameKite 0.2.0（3）",
                      "Build 200", "v0.2.0+0", "v0.2.0+3abc"):
            with self.subTest(notes=notes):
                self.assertIsNone(self.check(release(body=notes)).build)
        self.assertIsNone(self.check(release("v0.2.0+2", name="FrameKite 0.2.0（3）")).build)

    def test_one_uploaded_x64_archive_beside_sources_and_checksums(self):
        url = WEB + "/download/v0.2.0/" + ZIP
        assets = [package(name="FrameKite-Sources.zip"), package(name="SHA256SUMS.txt"),
                  package(browser_download_url=url)]
        self.assertEqual(self.check(release(assets=assets)), updates.Result("", "0.2.0", None, url, True))
        self.assertEqual(self.request.call_count, 1)
        request = self.request.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/Chengeeker/FrameKite/releases?per_page=100&page=1")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(dict(request.header_items()), {"Accept": "application/vnd.github+json", "User-agent": "FrameKite"})
        self.assertIsNone(request.data)
        self.assertGreater(self.request.call_args.kwargs["timeout"], 0)

    def test_unusable_or_ambiguous_assets_fall_back_to_the_version_page(self):
        for assets in (None, [], [package(name="FrameKite-Sources.zip")], [package(name=ZIP + ".sha256")],
                       [package(name="FrameKite-Windows-arm64.zip")], [package(state="new")],
                       [package(size=0)], [package(size=-1)], [package(size=True)], [package(size="1")],
                       [package(), package()]):
            with self.subTest(assets=assets):
                result = self.check(release(assets=assets, html_url="https://unrelated.invalid/"))
                self.assertEqual(result, updates.Result("", "0.2.0", None, WEB + "/tag/v0.2.0"))

    def test_wrong_host_path_protocol_or_tag_cannot_supply_a_download(self):
        safe = WEB + "/download/v0.2.0/" + ZIP
        for url in (safe.replace("https:", "http:"), safe.replace("github.com", "github.com@invalid.test"),
                    safe.replace("FrameKite/", "Other/"), safe.replace("v0.2.0", "v0.1.0"),
                    safe + "?redirect=bad", safe + "#bad", safe + "/../other", ""):
            with self.subTest(url=url):
                result = self.check(release(assets=[package(browser_download_url=url)]))
                self.assertEqual(result.url, WEB + "/tag/v0.2.0")
                self.assertFalse(result.direct)
        for tag in ("v0.2.0/other", "../1.0.0", "v0.2.0%2F", "v0.2.0\n", "nightly", None):
            self.assertEqual(self.check(release(tag)), updates.Result("暂无正式版"))
        self.assertIsNone(updates._NoRedirect().redirect_request(None, None, 302, "", {}, "https://invalid.test/"))

    def test_pagination_uses_fixed_repository_and_checks_all_pages(self):
        self.request.side_effect = [page([release()] * 100),
                                    page([release("v0.3.0")], '<https://invalid.test/>; rel="next"'),
                                    page([release("v0.4.0")])]
        self.assertEqual(updates.check(False, "0.1.0", 1).version, "0.4.0")
        self.assertEqual([call.args[0].full_url for call in self.request.call_args_list],
                         [f"https://api.github.com/repos/Chengeeker/FrameKite/releases?per_page=100&page={i}"
                          for i in (1, 2, 3)])

    def test_rate_limits_and_partial_failures(self):
        for status in (403, 429, 404, 503):
            self.request.side_effect = [page([release()] * 100), HTTPError("", status, "", {}, None)]
            expected = "请求过于频繁，请稍后重试" if status in (403, 429) else "检查失败"
            self.assertEqual(updates.check(False, "0.1.0", 1), updates.Result(expected))
        for error in (TimeoutError(), URLError("offline"), page(b"bad"), page({"message": "error"}),
                      page(b"\xff"), page(b" " * (updates._MAX_BYTES + 1)), page([], status=500)):
            self.request.side_effect = [error]
            self.assertEqual(updates.check(False, "0.1.0", 1), updates.Result("检查失败"))


class Channel(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "state"
        local = patch.object(framekite, "LOCAL", self.folder)
        local.start()
        self.addCleanup(local.stop)

    def test_default_save_reopen_and_revert_without_network(self):
        with patch.object(updates, "build_opener") as opener:
            self.assertFalse(updates.load_channel())
            self.assertFalse(self.folder.exists())
            for preview in (True, False):
                updates.save_channel(preview)
                self.assertIs(updates.load_channel(), preview)
                self.assertEqual(json.loads((self.folder / "updates.json").read_text("utf-8")), {"preview": preview})
            opener.assert_not_called()

    def test_corrupted_preference_defaults_to_stable(self):
        self.folder.mkdir()
        for data in (b"bad", b"\xff", b"[]", b'{"preview":1}', b'{"preview":"true"}'):
            (self.folder / "updates.json").write_bytes(data)
            self.assertFalse(updates.load_channel())

    def test_linked_preference_is_ignored_and_left_intact(self):
        updates.save_channel(True)
        other = self.folder / "another-profile.json"
        other.hardlink_to(self.folder / "updates.json")
        self.assertFalse(updates.load_channel())
        with self.assertRaises(OSError):
            updates.save_channel(False)
        self.assertEqual(json.loads(other.read_text("utf-8")), {"preview": True})

    def test_write_failure_propagates_and_preserves_the_last_choice(self):
        updates.save_channel(True)
        with patch.object(Path, "replace", side_effect=PermissionError()), self.assertRaises(OSError):
            updates.save_channel(False)
        self.assertTrue(updates.load_channel())
        self.assertEqual(list(self.folder.iterdir()), [self.folder / "updates.json"])
