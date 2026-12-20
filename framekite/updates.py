"""User-initiated checks of public FrameKite releases. Never download an asset here."""
from dataclasses import dataclass
from http.client import HTTPException
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

import framekite


_API = "https://api.github.com/repos/Chengeeker/FrameKite/releases"
_WEB = "https://github.com/Chengeeker/FrameKite/releases"
_PACKAGE = "FrameKite-Windows-x64.zip"
_PAGE_SIZE = 100
_MAX_BYTES = 4 * 1024 * 1024
_TAG = re.compile(r"[vV]?(?P<version>(?P<base>[0-9]{1,9}(?:\.[0-9]{1,9}){1,3})"
                  r"(?:-(?P<suffix>[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*))?)(?:\+(?P<build>[0-9]{1,10}))?")


@dataclass(frozen=True)
class Result:
    status: str
    version: str = ""
    build: int | None = None
    url: str = ""
    direct: bool = False


def _channel_path() -> Path:
    path = framekite.LOCAL / "updates.json"
    # A regular Windows 8.3 name can resolve to a different spelling of the same folder.
    if (path.is_symlink() or any(p.is_symlink() or p.is_junction() for p in path.absolute().parents)
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
        raise OSError("Unexpected channel settings location")
    return path


def load_channel() -> bool:
    try:
        path = _channel_path()
        if path.stat().st_size > 4096:
            return False
        data = json.loads(path.read_text("utf-8"))
        return isinstance(data, dict) and data.get("preview") is True
    except (OSError, ValueError, RecursionError):
        return False


def save_channel(preview: bool) -> None:
    path = _channel_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_text(json.dumps({"preview": preview}) + "\n", encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _releases():
    opener = build_opener(_NoRedirect())
    for page in range(1, 11):
        # Only use our own page URLs, never a URL supplied in a Link header.
        url = f"{_API}?per_page={_PAGE_SIZE}&page={page}"
        request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "FrameKite"})
        with opener.open(request, timeout=12) as response:
            if response.status != 200:
                raise HTTPError(url, response.status, "GitHub", response.headers, None)
            data = response.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise ValueError("Release page too large")
            rows = json.loads(data.decode("utf-8"))
            if not isinstance(rows, list) or len(rows) > _PAGE_SIZE:
                raise ValueError("Invalid release list")
            more = 'rel="next"' in response.headers.get("Link", "")
        yield from rows
        if len(rows) < _PAGE_SIZE and not more:
            return
    raise ValueError("Incomplete release list")


def _order(match):
    numbers = tuple(int(part) for part in match["base"].split("."))
    suffix = re.findall(r"[0-9]+|[a-z]+", (match["suffix"] or "").lower())
    parts = tuple((0, int(part)) if part.isdigit() else (1, part) for part in suffix)
    return numbers + (0,) * (4 - len(numbers)), not suffix, parts


def _build(row, match):
    # Accept only an explicit label for this version, without crossing a line break.
    version = re.escape(match["version"])
    app = r"(?<![\w.-])FrameKite[ \t]+(?:帧鸢[ \t]+)?v?"
    label = re.compile(
        rf"{app}{version}[ \t]*[（(]([0-9]{{1,10}})[）)]"
        rf"|(?:{app}|^[ \t#*>`-]*v){version}\+([0-9]{{1,10}})(?![a-z0-9_.+-])", re.I | re.M)
    codes = {int(match["build"])} if match["build"] else set()
    for text in (row.get("name"), row.get("body")):
        if isinstance(text, str):
            codes.update(int(a or b) for a, b in label.findall(text))
    if len(codes) == 1:
        code = codes.pop()
        if 0 < code <= 2_147_483_647:
            return code
    return None


def _link(row):
    tag = row["tag_name"]
    encoded = quote(tag, safe="")
    assets = row.get("assets")
    if not isinstance(assets, list):
        return f"{_WEB}/tag/{encoded}", False
    packages = [item for item in assets if isinstance(item, dict) and item.get("name") == _PACKAGE]
    if len(packages) == 1:
        asset = packages[0]
        size = asset.get("size")
        url = f"{_WEB}/download/{encoded}/{_PACKAGE}"
        raw = f"{_WEB}/download/{tag}/{_PACKAGE}"
        if (asset.get("state") == "uploaded" and type(size) is int and size > 0
                and asset.get("browser_download_url", url) in (url, raw)):
            return url, True
    return f"{_WEB}/tag/{encoded}", False


def check(preview: bool, installed: str, build: int) -> Result:
    current = _TAG.fullmatch(installed)
    if not current:
        return Result("检查失败")
    best = None
    try:
        for row in _releases():
            if not isinstance(row, dict) or row.get("draft") is not False or row.get("prerelease") is not preview:
                continue
            tag = row.get("tag_name")
            match = _TAG.fullmatch(tag) if isinstance(tag, str) and len(tag) <= 128 else None
            if not match:
                continue
            number = _build(row, match)
            rank = _order(match), number or 0
            if best is None or rank > best[0]:
                best = rank, match["version"], number, row
    except HTTPError as error:
        error.close()
        return Result("请求过于频繁，请稍后重试" if error.code in (403, 429) else "检查失败")
    except (OSError, HTTPException, ValueError, RecursionError):
        return Result("检查失败")

    if best is None:
        return Result("暂无预发行版" if preview else "暂无正式版")
    rank, version, number, row = best
    if rank <= (_order(current), build):
        return Result("已是最新版本")
    url, direct = _link(row)
    return Result("", version, number, url, direct)
