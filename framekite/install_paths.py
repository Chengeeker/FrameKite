"""Per-machine installation folders, independent of imported graphics presets."""
import configparser
from pathlib import Path
import re
import tempfile

from framekite import LOCAL

LOCATIONS = LOCAL / "paths.ini"
DEFAULT_GAME = Path(r"C:\Program Files\miHoYo Launcher\games\Genshin Impact Game")
DEFAULT_LOSSLESS = Path(r"C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling")


def _directory(value, name):
    path = Path(value)
    if (not path.is_absolute() or not re.fullmatch("[A-Za-z]:", path.drive)
            or ".." in path.parts or any(c in value[2:] for c in '\n\r\0:*?"<>|')):
        raise ValueError(f".local/paths.ini 的 {name} 需要本机绝对目录，不含引号或命令行参数。")
    return path


def load_paths(file=LOCATIONS):
    try:
        # Windows may expand a normal 8.3 short name when resolving a path.
        # Check actual links without rejecting two names for the same folder.
        if file.is_symlink() or any(p.is_symlink() or p.is_junction() for p in file.absolute().parents):
            raise ValueError("安装路径配置不能使用链接。")
        with file.open("r", encoding="utf-8-sig") as stream:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_file(stream)
    except FileNotFoundError:
        return DEFAULT_GAME / "YuanShen.exe", DEFAULT_LOSSLESS
    except (OSError, UnicodeError, configparser.Error) as exc:
        raise ValueError("请按 docs/paths.example.ini 检查 .local/paths.ini 并保存为 UTF-8。") from exc
    if (parser.sections() != ["paths"] or parser.defaults()
            or set(parser["paths"]) - {"game_dir", "lossless_dir"}):
        raise ValueError(".local/paths.ini 只接受 [paths] 下的 game_dir 和 lossless_dir。")
    settings = parser["paths"]
    game = _directory(settings.get("game_dir", str(DEFAULT_GAME)), "game_dir")
    lossless = _directory(settings.get("lossless_dir", str(DEFAULT_LOSSLESS)), "lossless_dir")
    return game / "YuanShen.exe", lossless


def save_paths(game, lossless, expected, file=LOCATIONS):
    """Update only installation folders after a user-selected change."""
    if load_paths(file) != expected:
        raise ValueError("路径已从其他窗口修改，请重新打开设置。")
    for selected, previous, name in ((game, expected[0], "YuanShen.exe"),
                                     (lossless, expected[1] / "LosslessScaling.exe", "LosslessScaling.exe")):
        _directory(str(selected.parent), name)
        if selected.name.lower() != name.lower() or (selected != previous and not selected.is_file()):
            raise ValueError(f"请选择安装目录中的 {name}。")
    file.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_text(f"[paths]\ngame_dir = {game.parent}\nlossless_dir = {lossless.parent}\n",
                        encoding="utf-8")
        if load_paths(temp) != (game, lossless.parent) or load_paths(file) != expected:
            raise ValueError("无法核验安装目录，保留原设置。")
        temp.replace(file)
    finally:
        temp.unlink(missing_ok=True)


GAME, LOSSLESS_DIR = load_paths()
