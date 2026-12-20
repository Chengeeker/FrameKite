"""Website policy for the video workspace. No network or browser history access."""
from dataclasses import dataclass
from ipaddress import ip_address
import re
from urllib.parse import urlsplit


# Match DNS label boundaries, including subdomains. Do not claim all of qq.com,
# gamer.com.tw, etc. just because they host one player.
DANMAKU = {
    "bilibili.com": "哔哩哔哩", "bilibili.tv": "Bilibili 国际版", "acfun.cn": "AcFun",
    "iqiyi.com": "爱奇艺", "v.qq.com": "腾讯视频", "youku.com": "优酷",
    "mgtv.com": "芒果 TV", "miguvideo.com": "咪咕视频", "tv.sohu.com": "搜狐视频",
    "le.com": "乐视", "pptv.com": "PP 视频", "douyin.com": "抖音",
    "live.kuaishou.com": "快手直播", "douyu.com": "斗鱼", "huya.com": "虎牙",
    "ani.gamer.com.tw": "动画疯",
    "wetv.vip": "WeTV", "viki.com": "Viki", "nicovideo.jp": "Niconico",
}
DAILY = {
    "youtube.com": "YouTube", "youtu.be": "YouTube", "youtube-nocookie.com": "YouTube",
    "vimeo.com": "Vimeo", "twitch.tv": "Twitch", "netflix.com": "Netflix",
    "dailymotion.com": "Dailymotion",
}
MODES = {"bottom": "日常", "both": "弹幕"}
MAX_RULES = 128
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def hostname(address, *, bare=False):
    """Discard the path, port and credentials. A document must have an HTTP(S) URL."""
    if not isinstance(address, str):
        return ""
    address = address.strip()
    if not address or len(address) > 32768 or any(c in address for c in "\r\n\t\\\x00"):
        return ""
    if bare and not address.lower().startswith(("http://", "https://")):
        address = "https://" + address
    try:
        url = urlsplit(address)
        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
            return ""
        if url.port is not None and not 1 <= url.port <= 65535:
            return ""
        host = url.hostname.encode("idna").decode("ascii").lower().removesuffix(".")
        if ":" in host or re.fullmatch("[.0-9]+", host):
            return str(ip_address(host)) if "%" not in host else ""
        if len(host) > 253 or not all(LABEL.fullmatch(part) for part in host.split(".")):
            return ""
        return host if "." in host or host == "localhost" else ""
    except ValueError:
        return ""


def rule_host(address):
    """Allow an IPv6 literal returned by hostname() to round-trip as a rule."""
    if isinstance(address, str) and re.fullmatch("[0-9a-fA-F:]*:[0-9a-fA-F:]+", address):
        address = "[" + address + "]" if address.count(":") > 1 else address
    return hostname(address, bare=True)


def checked_rules(values):
    if (not isinstance(values, dict) or len(values) > MAX_RULES+len(BUILTINS)
            or len(values.keys() - BUILTINS.keys()) > MAX_RULES):
        raise ValueError(f"最多可添加 {MAX_RULES} 个自定义域名。内置规则不占用名额。")
    for host, mode in values.items():
        if not host or host != rule_host(host) or not isinstance(mode, str) or mode not in MODES:
            raise ValueError("网站规则中的域名或方案无效。")
    return dict(values)


@dataclass(frozen=True)
class Match:
    protection: str
    site: str
    custom: bool = False

    @property
    def summary(self):
        return self.site + " · " + MODES[self.protection] + ("（自定）" if self.custom else "")


# The factory list is a reference, never a second copy of the user's preferences.
# Keep a domain per row so an existing alias override can be edited independently.
BUILTINS = {host: Match(mode, label)
            for mode, sites in (("both", DANMAKU), ("bottom", DAILY))
            for host, label in sites.items()}


def classify(host, rules=None):
    """Return only a friendly label and a band policy. Never send a URL to the UI."""
    if not host:
        return Match("bottom", "未识别网站")
    parts = host.split(".")
    names = [host] if ":" in host or re.fullmatch("[.0-9]+",host) else [
        ".".join(parts[i:]) for i in range(len(parts))
    ]
    base = next((BUILTINS[name] for name in names if name in BUILTINS), None)
    if rules:
        for name in names:
            if name in rules:
                return Match(rules[name], base.site if base else "网站规则", True)
    return base or Match("bottom", "其他网站")


def edit_builtin(rules, host, mode=None):
    """Set one override, or reset it. Respect separate user rules for a parent domain."""
    if host not in BUILTINS or (mode is not None and mode not in MODES):
        raise ValueError("请选择内置网站和支持的方案。")
    result = dict(rules)
    result.pop(host, None)
    if mode is not None and mode != classify(host, result).protection:
        result[host] = mode
    return result


def reset_builtins(rules):
    """Never discard manually added domains, including more specific subdomains."""
    return {host: mode for host, mode in rules.items() if host not in BUILTINS}
