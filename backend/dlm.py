#!/usr/bin/python3
"""dlm: the download manager behind the Omarchy "Downloads" bar plugin.

aria2 moves the bytes (many connections per file, resume, mirrors, FTP,
BitTorrent and magnet links); yt-dlp grabs video and audio from web pages.
This daemon owns the list, the queue, the schedule, the browser and clipboard
catchers and the notifications, and talks to the bar over a private socket.

Run as `dlm serve` (the dlm.service user unit). Everything else is a client:
`dlm add URL`, `dlm ls`, `dlm pause ID`, `dlm native-host` (for the browser
extension), `dlm install`.

Stdlib only, run by /usr/bin/python3 (never a PATH python, see the README).
"""

import asyncio
import base64
import email.message
import errno
import fcntl
import hashlib
import http.client
import itertools
import json
import logging
import logging.handlers
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

VERSION = "1.0.0"
APP = "dlm"
HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.realpath(__file__))
PLUGIN_DIR = os.path.dirname(HERE)
WRAPPER = os.path.join(HERE, "dlm")


def _xdg(var, default):
    value = os.environ.get(var, "")
    return value if os.path.isabs(value) else default


CONFIG_HOME = _xdg("XDG_CONFIG_HOME", os.path.join(HOME, ".config"))
CONFIG_DIR = os.path.join(CONFIG_HOME, APP)
DATA_DIR = os.path.join(_xdg("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), APP)
STATE_DIR = os.path.join(_xdg("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), APP)
RUNTIME_DIR = os.path.join(_xdg("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid()), APP)
SOCKET_PATH = os.path.join(RUNTIME_DIR, "ctl.sock")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
ITEMS_FILE = os.path.join(DATA_DIR, "downloads.json")
LOG_FILE = os.path.join(STATE_DIR, "dlm.log")

MAX_LINE = 1 << 20          # one request or event line
MAX_URLS = 1000             # per add, batch patterns included
MAX_ITEMS = 2000            # finished ones beyond this are dropped, oldest first
CAPTURE_WAIT = 240          # seconds a browser download waits for the confirm card
MAX_PENDING = 10            # browser downloads waiting for an answer at once
PROBE_DEADLINE = 40         # seconds a look at a link may take in all
# Characters that change how a name reads without being seen: direction marks
# and overrides, isolates, line and paragraph separators, the byte-order mark.
INVISIBLE = frozenset([0x061C, 0x200E, 0x200F, 0x2028, 0x2029, 0xFEFF]
                      + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A)))
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Filesystems whose files can't have holes: a write far into a file makes the
# driver fill everything before it with zeros first. On these a download is
# written front to back. ("fuseblk" is ntfs-3g.)
NO_HOLES = frozenset(["ntfs", "ntfs3", "fuseblk", "vfat", "msdos", "exfat", "hfsplus"])
PART_SUFFIX = ".dlm-part"   # what our own fetch writes into until a file is whole
MAX_TRACKED = 10000         # files a download keeps a record of, for removing them
SPACE_MARGIN = 256 << 20    # left free on a drive besides what a download needs
# aria2's error codes for trouble with the disk, said plainly. The cause
# (the system's own words) is only in aria2's log.
DISK_ERRORS = {"9": "Not enough space on the drive", "15": "Couldn't open the file",
               "16": "Couldn't create the file", "17": "Couldn't write to the drive",
               "18": "Couldn't create the folder"}

log = logging.getLogger(APP)


# ---------------------------------------------------------------------------
# Settings

CATEGORY_EXTS = {
    "video": "mp4 mkv webm avi mov wmv flv m4v mpg mpeg mpe ts m2ts 3gp ogv vob rm rmvb asf",
    "music": "mp3 m4a aac flac wav ogg oga opus wma aif aiff ape alac mka mid midi",
    "documents": "pdf doc docx xls xlsx ppt pptx pps ppsx odt ods odp txt rtf csv epub mobi azw3 djvu",
    "compressed": "zip rar 7z tar gz tgz bz2 tbz2 xz txz zst lz lzma lz4 cab arj z ace sit sitx r00 r01",
    "programs": "exe msi deb rpm apk appimage flatpak flatpakref snap dmg pkg run bin iso img jar",
    "images": "jpg jpeg png gif webp bmp tif tiff svg heic heif avif psd xcf",
}
EXT_CATEGORY = {ext: cat for cat, exts in CATEGORY_EXTS.items() for ext in exts.split()}
CATEGORY_FOLDERS = {
    "video": "Video", "music": "Music", "documents": "Documents",
    "compressed": "Compressed", "programs": "Programs", "images": "Images",
}
CATEGORIES = list(CATEGORY_FOLDERS) + ["other"]

DEFAULT_CATCH = " ".join(
    CATEGORY_EXTS["video"].split() + CATEGORY_EXTS["music"].split()
    + CATEGORY_EXTS["compressed"].split() + CATEGORY_EXTS["programs"].split() + ["pdf", "torrent"])

VIDEO_QUALITIES = ["best", "2160", "1440", "1080", "720", "480", "360", "audio"]
AFTER_DONE = ["none", "suspend", "poweroff"]
COOKIE_BROWSERS = ("", "chrome", "chromium", "brave", "firefox", "edge", "vivaldi", "opera")

DEFAULT_SETTINGS = {
    "dir": "~/Downloads",
    "sortFolders": False,       # put files in Video/, Music/, … under the folder
    "maxActive": 3,             # downloads at once
    "connections": 16,          # per download
    "minSplitMB": 1,            # smallest piece a connection takes
    "speedLimit": 0,            # bytes/s for everything, 0 = no limit
    "uploadLimit": 0,           # bytes/s for torrents
    "seedRatio": 0.0,           # 0 = stop a torrent as soon as it's done
    "maxTries": 5,
    "userAgent": "",
    "proxy": "",
    "notify": True,
    "browserCatch": True,       # the extension hands browser downloads over
    "browserAsk": True,         # show the card before starting one
    "browserMinKB": 0,
    "catchTypes": DEFAULT_CATCH,
    "videoButton": True,        # the extension's button on web videos
    "clipboard": True,          # offer to download copied links
    "videoQuality": "best",
    "videoActive": 2,
    "videoCookies": "",         # "" or a browser yt-dlp can read cookies from
    "schedule": {"enabled": False, "start": "02:00", "stop": "", "days": [0, 1, 2, 3, 4, 5, 6]},
    "afterDone": "none",        # one-shot: none, suspend or poweroff
}

LIMITS = {
    "maxActive": (1, 20), "connections": (1, 16), "minSplitMB": (1, 1024),
    "speedLimit": (0, 1 << 40), "uploadLimit": (0, 1 << 40), "maxTries": (0, 100),
    "browserMinKB": (0, 1 << 30), "videoActive": (1, 8),
}


def clean_settings(raw, base=None):
    """Merge a (possibly partial, possibly hostile) dict onto valid settings."""
    out = json.loads(json.dumps(base if base is not None else DEFAULT_SETTINGS))
    for key, default in DEFAULT_SETTINGS.items():
        out.setdefault(key, json.loads(json.dumps(default)))
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        if key not in DEFAULT_SETTINGS:
            continue
        default = DEFAULT_SETTINGS[key]
        if key in LIMITS:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            lo, hi = LIMITS[key]
            out[key] = max(lo, min(hi, number))
        elif key == "seedRatio":
            try:
                out[key] = max(0.0, min(100.0, float(value)))
            except (TypeError, ValueError):
                pass
        elif isinstance(default, bool):
            out[key] = bool(value)
        elif key == "dir":
            if isinstance(value, str) and value.strip():
                path = os.path.expanduser(value.strip())
                if os.path.isabs(path) and not CONTROL.search(path):
                    out[key] = value.strip()[:4096]
        elif key == "videoQuality":
            if value in VIDEO_QUALITIES:
                out[key] = value
        elif key == "afterDone":
            if value in AFTER_DONE:
                out[key] = value
        elif key == "videoCookies":
            if value in COOKIE_BROWSERS:
                out[key] = value
        elif key == "catchTypes":
            if isinstance(value, str):
                exts = re.findall(r"[a-z0-9]{1,10}", value.lower())
                out[key] = " ".join(dict.fromkeys(exts))[:2000]
        elif key in ("userAgent", "proxy"):
            if isinstance(value, str) and not re.search(r"[\x00-\x1f\x7f]", value):
                value = value.strip()[:500]
                # aria2 and urllib both speak HTTP proxies only.
                if key == "proxy" and value and not re.match(r"^https?://[^\s/]+(:\d+)?/?$", value):
                    continue
                out[key] = value
        elif key == "schedule":
            if isinstance(value, dict):
                sched = out["schedule"]
                if "enabled" in value:
                    sched["enabled"] = bool(value["enabled"])
                for edge in ("start", "stop"):
                    if edge in value and isinstance(value[edge], str):
                        text = value[edge].strip()
                        if text == "" and edge == "stop":
                            sched[edge] = ""
                        elif re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", text):
                            hh, mm = text.split(":")
                            sched[edge] = "%02d:%s" % (int(hh), mm)
                if isinstance(value.get("days"), list):
                    sched["days"] = sorted({int(d) for d in value["days"]
                                            if isinstance(d, int) and 0 <= d <= 6})
    return out


# ---------------------------------------------------------------------------
# Small helpers

def private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private(path, data):
    """Write a file only we can read, replacing the old one in one step."""
    tmp = "%s.%s.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def now():
    return time.time()


def new_id():
    return secrets.token_hex(4)


def new_gid():
    return secrets.token_hex(8)


def has_control(text):
    return bool(re.search(r"[\x00-\x1f\x7f]", text))


def json_text(text):
    """A JSON string from a line of yt-dlp output, or ""."""
    try:
        value = json.loads(text)
    except ValueError:
        return ""
    return value if isinstance(value, str) else ""


def remove_quietly(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def safe_name(name, limit=240):
    """A plain file name: no folders, no control characters, not hidden."""
    if not isinstance(name, str):
        return ""
    name = name.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch >= " " and not "\x7f" <= ch <= "\x9f"
                   and ord(ch) not in INVISIBLE)
    name = name.strip().lstrip(".").strip()
    if name in ("", ".", ".."):
        return ""
    raw = name.encode("utf-8")
    if len(raw) > limit:
        stem, dot, ext = name.rpartition(".")
        ext = ext if dot and 0 < len(ext.encode()) <= 16 else ""
        keep = limit - (len(ext.encode()) + 1 if ext else 0)
        stem = (stem if ext else name).encode("utf-8")[:keep].decode("utf-8", "ignore").rstrip()
        name = stem + ("." + ext if ext else "")
    return name


def ext_of(name):
    base = (name or "").lower().rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return base.rsplit(".", 1)[-1]


def category_of(name, kind="file", audio=False):
    if kind == "video":
        return "music" if audio else "video"
    return EXT_CATEGORY.get(ext_of(name), "other")


def name_from_url(url):
    if url.startswith("magnet:"):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        return safe_name((query.get("dn") or [""])[0])
    path = urllib.parse.urlsplit(url).path
    return safe_name(urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1]))


def check_url(url):
    """Return a cleaned download address, or raise ValueError."""
    if not isinstance(url, str):
        raise ValueError("not text")
    url = url.strip()
    if not url or len(url) > 16384:
        raise ValueError("empty or too long")
    if url.startswith("magnet:?"):
        if has_control(url) or " " in url:
            raise ValueError("bad magnet link")
        return url
    if has_control(url):
        raise ValueError("control characters in the link")
    url = url.replace(" ", "%20")
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise ValueError("not a link")
    if parts.scheme.lower() not in ("http", "https", "ftp", "sftp"):
        raise ValueError("only http, https, ftp, sftp and magnet links")
    if not host:
        raise ValueError("no host in the link")
    return url


def host_of(url):
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


BATCH = re.compile(r"\[(\d+)-(\d+)(?::(\d+))?\]|\[([a-z])-([a-z])\]|\[([A-Z])-([A-Z])\]")


def expand_batch(url, cap=MAX_URLS):
    """IDM-style batch links: file[01-20].jpg, part[a-f].rar, img[0-100:5].png."""
    groups = list(BATCH.finditer(url))
    if not groups:
        return [url]
    choices = []
    for m in groups:
        if m.group(1) is not None:
            a, b, step = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
            width = len(m.group(1)) if m.group(1).startswith("0") and len(m.group(1)) > 1 else 0
            if step < 1 or b < a:
                raise ValueError("bad range %s" % m.group(0))
            if (b - a) // step + 1 > cap:
                raise ValueError("more than %d links" % cap)
            choices.append([str(n).zfill(width) for n in range(a, b + 1, step)])
        else:
            a, b = (m.group(4), m.group(5)) if m.group(4) else (m.group(6), m.group(7))
            if b < a:
                raise ValueError("bad range %s" % m.group(0))
            choices.append([chr(c) for c in range(ord(a), ord(b) + 1)])
    total = 1
    for c in choices:
        total *= len(c)
    if total > cap:
        raise ValueError("more than %d links" % cap)
    out = []
    for combo in itertools.product(*choices):
        pieces, last = [], 0
        for m, value in zip(groups, combo):
            pieces.append(url[last:m.start()])
            pieces.append(value)
            last = m.end()
        pieces.append(url[last:])
        out.append("".join(pieces))
    return out


VIDEO_HOSTS = (
    "youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "twitch.tv", "tiktok.com",
    "instagram.com", "facebook.com", "fb.watch", "x.com", "twitter.com", "reddit.com",
    "v.redd.it", "soundcloud.com", "bandcamp.com", "bilibili.com", "rumble.com",
    "odysee.com", "streamable.com", "mixcloud.com", "nebula.tv", "kick.com",
    "threads.net", "bsky.app", "9gag.com", "imgur.com", "archive.org", "peertube.tv",
)


def is_video_site(url):
    host = host_of(url).lower()
    return any(host == h or host.endswith("." + h) for h in VIDEO_HOSTS)


def is_torrent(url):
    if url.startswith("magnet:"):
        return True
    return urllib.parse.urlsplit(url).path.lower().endswith(".torrent")


def clean_header_value(value, limit=16384):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if has_control(value) or len(value) > limit:
        return ""
    return value


def clean_cookies(cookies):
    """Browser cookies arrive as a list of {name, value} or a header string."""
    if isinstance(cookies, str):
        return clean_header_value(cookies, 65536)
    if not isinstance(cookies, list):
        return ""
    parts = []
    for c in cookies[:300]:
        if not isinstance(c, dict):
            continue
        name, value = c.get("name"), c.get("value")
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        if not re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,256}", name):
            continue
        if has_control(value) or ";" in value or len(value) > 8192:
            continue
        parts.append("%s=%s" % (name, value))
    return "; ".join(parts)[:65536]


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (n, unit)
        n /= 1024
    return "%d B" % n


def parse_rate(text):
    """'2M', '512k', '1.5MB', '0' → bytes per second."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmg]?)(?:i?b)?(?:/s)?\s*", str(text).lower())
    if not m:
        raise ValueError("speed like 512K, 2M or 0")
    return int(float(m.group(1)) * {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(2)])


def markup_escape(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def find_tool(name):
    for path in ("/usr/bin/" + name, "/usr/local/bin/" + name):
        if os.access(path, os.X_OK):
            return path
    return shutil.which(name) or ""


def as_int(value, default=-1):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Peeking at a link before downloading it

# Headers that may follow a redirect to another host; cookies, logins and
# anything else given for the first host stay behind.
PORTABLE_HEADERS = ("user-agent", "accept", "accept-encoding", "referer", "range")


def same_origin(a, b):
    """Whether cookies, extra headers and a login given for address a may be
    sent to address b: the same host and port, and never from https down to
    http (from http up to https on the usual ports is fine)."""
    pa, pb = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
    ha, hb = (pa.hostname or "").lower(), (pb.hostname or "").lower()
    if not ha or ha != hb:
        return False
    try:
        porta, portb = pa.port, pb.port
    except ValueError:
        return False
    usual = {"http": 80, "https": 443}
    if pa.scheme == pb.scheme:
        return pa.scheme in usual and (porta or usual[pa.scheme]) == (portb or usual[pb.scheme])
    return pa.scheme == "http" and pb.scheme == "https" and porta in (None, 80) and portb in (None, 443)


DEFAULT_UA = "Mozilla/5.0 (X11; Linux x86_64) dlm/" + VERSION


class _WebOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but only to http(s), and once the chain leaves the
    first host (or steps down from https) send nothing but portable headers."""

    left = False

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme not in ("http", "https"):
            return None
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        if not same_origin(req.full_url, newurl):
            self.left = True
        if self.left:
            for key in list(new.headers):
                if key.lower() not in PORTABLE_HEADERS:
                    del new.headers[key]
            new.unredirected_hdrs.clear()
        return new


def probe_sync(url, referer="", cookies="", user_agent="", proxy="", timeout=12, extra=()):
    """HEAD (or a one-byte GET) to learn name, size, type and resumability.

    "sameHost" says whether every redirect stayed on the link's own host, so
    cookies and logins given for it were never sent anywhere else."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        return {"ok": False, "error": "can only look at http(s) links"}
    redirects = _WebOnlyRedirects()
    opener = urllib.request.build_opener(
        redirects, urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
    headers = {"User-Agent": user_agent or DEFAULT_UA,
               "Accept": "*/*", "Accept-Encoding": "identity"}
    if referer:
        headers["Referer"] = referer
    if cookies:
        headers["Cookie"] = cookies
    for line in extra:
        key, _, value = line.partition(":")
        headers[key.strip()] = value.strip()
    last_error, left, final_seen = "", False, ""
    for method in ("HEAD", "GET"):
        h = dict(headers)
        if method == "GET":
            h["Range"] = "bytes=0-0"
        req = urllib.request.Request(url, headers=h, method=method)
        redirects.left = False
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            last_error = "HTTP %d" % e.code
            left = left or redirects.left
            final_seen = e.geturl() or final_seen
            e.close()
            continue
        except (urllib.error.URLError, OSError, ValueError) as e:
            last_error = str(getattr(e, "reason", e))[:200]
            left = left or redirects.left
            break
        with resp:
            info = resp.headers
            status = resp.status
            final = resp.geturl()
            size = -1
            resumable = info.get("Accept-Ranges", "").lower() == "bytes"
            m = re.match(r"bytes\s+\d+-\d+/(\d+)", info.get("Content-Range", ""))
            if status == 206 and m:
                size, resumable = int(m.group(1)), True
            elif info.get("Content-Length", "").isdigit() and (method == "HEAD" or status == 200):
                size = int(info["Content-Length"])
            name = ""
            disposition = info.get("Content-Disposition", "")
            if disposition:
                msg = email.message.Message()
                msg["content-disposition"] = disposition[:4096]
                try:
                    name = safe_name(msg.get_filename() or "")
                except (ValueError, LookupError):
                    name = ""
            if not name:
                name = name_from_url(final) or name_from_url(url)
            ctype = (info.get("Content-Type", "") or "").split(";")[0].strip().lower()[:100]
            if name and "." not in name and ctype:
                guess = {"application/zip": "zip", "application/pdf": "pdf",
                         "video/mp4": "mp4", "audio/mpeg": "mp3",
                         "application/x-bittorrent": "torrent"}.get(ctype)
                if guess:
                    name += "." + guess
            return {"ok": True, "name": name, "size": size, "type": ctype,
                    "resumable": resumable, "finalUrl": final if final != url else "",
                    "sameHost": not redirects.left,
                    "page": ctype in ("text/html", "application/xhtml+xml")}
    return {"ok": False, "error": last_error or "no answer", "sameHost": not left,
            "finalUrl": final_seen if final_seen != url else ""}


class FetchError(OSError):
    """Why a fetch stopped; a permanent one isn't worth another try."""

    def __init__(self, message, permanent=False):
        super().__init__(message)
        self.permanent = permanent


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Hand every redirect back to the caller, which decides about each hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


REDIRECT_CODES = (301, 302, 303, 307, 308)


def open_checked(url, cookies="", extra=(), referer="", user_agent="", proxy="",
                 timeout=30, offset=0, hops=10):
    """GET url, following its redirects one hop at a time. Cookies, extra
    headers and a login go to a hop only while every hop so far stayed on the
    link's own origin (same_origin); once one leaves it they are gone for good.
    Returns the open response; HTTP errors other than redirects raise."""
    opener = urllib.request.build_opener(
        _NoRedirects(), urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
    portable = {"User-Agent": user_agent or DEFAULT_UA, "Accept": "*/*", "Accept-Encoding": "identity"}
    if referer:
        portable["Referer"] = referer
    private = {}
    if cookies:
        private["Cookie"] = cookies
    for line in extra:
        key, _, value = line.partition(":")
        if key.strip():
            private[key.strip()] = value.strip()
    first, carry = url, True
    for _ in range(hops + 1):
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise FetchError("a redirect led somewhere other than a web address", permanent=True)
        carry = carry and same_origin(first, url)
        headers = {**portable, **private} if carry else dict(portable)
        if offset:
            headers["Range"] = "bytes=%d-" % offset
        try:
            return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location", "") if e.code in REDIRECT_CODES else ""
            if not location:
                raise
            e.close()
            url = urllib.parse.urljoin(url, location.strip())
    raise FetchError("too many redirects", permanent=True)


def checksum_ok(path, spec):
    """Whether a file matches an aria2-style checksum, "sha-256=hex"."""
    algo, _, want = spec.partition("=")
    algo, want = algo.strip().lower(), want.strip().lower()
    if algo == "adler32":
        value = 1
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                value = zlib.adler32(block, value)
        return "%08x" % value == want
    try:
        h = hashlib.new(algo.replace("-", ""))
    except ValueError:
        return False
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest() == want


def place_file(part, target):
    """Give a finished file its name, never over a file that is there."""
    base, ext = os.path.splitext(target)
    for n in range(10000):
        name = target if n == 0 else "%s.%d%s" % (base, n, ext)
        try:
            os.link(part, name)
        except FileExistsError:
            continue
        except OSError:
            # No hard links here (FAT, exFAT): check, then rename.
            if os.path.lexists(name):
                continue
            os.rename(part, name)
            return name
        os.unlink(part)
        return name
    raise FetchError("no free name for %s" % os.path.basename(target), permanent=True)


def fetch_once(conf, tag, say):
    """One go at a fetch. True when the whole file is in the part file, False
    when it has to start again from the beginning."""
    part = conf["part"]
    gone = os.path.basename(part)
    try:
        st = os.lstat(part)
    except FileNotFoundError:
        st = None
    if st is not None and (conf.get("fresh") or not stat.S_ISREG(st.st_mode)):
        raise FetchError("a file named %s is in the way" % gone, permanent=True)
    offset = st.st_size if st is not None else 0
    try:
        resp = open_checked(conf["url"], conf.get("cookies", ""), conf.get("headers", ()),
                            conf.get("referer", ""), conf.get("userAgent", ""), conf.get("proxy", ""),
                            30, offset)
    except urllib.error.HTTPError as e:
        if e.code != 416 or not offset:
            raise
        m = re.match(r"bytes \*/(\d+)", e.headers.get("Content-Range", ""))
        e.close()
        if m and int(m.group(1)) == offset:
            return True                     # it was all here already
        os.truncate(part, 0)
        return False
    with resp:
        status, headers = resp.status, resp.headers
        if status == 206:
            m = re.match(r"bytes (\d+)-\d+/(\d+|\*)", headers.get("Content-Range", ""))
            if not m or int(m.group(1)) != offset:
                os.truncate(part, 0)
                return False
            total = int(m.group(2)) if m.group(2) != "*" else -1
        elif status == 200:
            offset = 0                      # the whole file again
            length = headers.get("Content-Length", "")
            total = int(length) if length.isdigit() else -1
        else:
            raise FetchError("the server answered %d" % status, permanent=True)
        flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        if st is None:
            flags |= os.O_EXCL
        try:
            fd = os.open(part, flags, 0o644)
        except FileExistsError:
            raise FetchError("a file named %s is in the way" % gone, permanent=True)
        except OSError as e:
            raise FetchError("couldn't write to the drive: %s" % e.strerror, permanent=True)
        if st is None:
            say("%s-part]" % tag)           # the part file is ours: it may be deleted with the download
        limit = max(0, int(conf.get("limit") or 0))
        done = offset
        start = time.monotonic()
        window, last = [(start, done)], 0.0
        with os.fdopen(fd, "wb") as f:
            try:
                f.seek(offset)
                f.truncate(offset)
                while True:
                    chunk = resp.read(1 << 17)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    t = time.monotonic()
                    if limit:
                        ahead = (done - offset) / limit - (t - start)
                        if ahead > 0:
                            time.sleep(ahead)
                            t = time.monotonic()
                    if t - last >= 0.5:
                        window = [w for w in window if t - w[0] <= 3] + [(t, done)]
                        t0, d0 = window[0]
                        speed = int((done - d0) / (t - t0)) if t > t0 else 0
                        say("%s] %d|%d|%d" % (tag, done, total, speed))
                        last = t
                f.flush()
                os.fsync(f.fileno())
            except OSError as e:
                if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)):
                    raise
                raise FetchError("couldn't write to the drive: %s" % (e.strerror or e), permanent=True)
    if total > 0 and done < total:
        raise FetchError("the connection closed early")
    say("%s] %d|%d|0" % (tag, done, total if total > 0 else done))
    return True


def fetch_main(conf_path):
    """dlm.py _fetch CONF: the engine's own transfer of a web file whose
    cookies, extra headers or login must stay on the link's own origin, which
    aria2 can't promise (open_checked). One connection; picks up where its
    .dlm-part file ends; prints progress lines for the engine like yt-dlp."""
    try:
        with open(conf_path, encoding="utf-8") as f:
            conf = json.load(f)
    finally:
        remove_quietly(conf_path)
    tag = "[dlm-%s" % conf["mark"]

    def say(line):
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    def fail(message):
        sys.stderr.write("ERROR: %s\n" % message)
        sys.stderr.flush()
        return 1

    tries, attempt, last = max(0, int(conf.get("tries", 5))), 0, ""
    try:
        while True:
            attempt += 1
            wait = min(30, 2 * attempt)
            try:
                if fetch_once(conf, tag, say):
                    break
                last, wait = "the server started the file over", 0
            except FetchError as e:
                if e.permanent:
                    return fail(e)
                last = str(e)
            except urllib.error.HTTPError as e:
                last = "the server answered %d %s" % (e.code, e.reason)
                if 400 <= e.code < 500 and e.code not in (408, 425, 429):
                    return fail(last)
            except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
                last = str(getattr(e, "reason", None) or e) or type(e).__name__
            if tries and attempt >= tries:
                return fail(last)
            time.sleep(wait)
        if conf.get("checksum") and not checksum_ok(conf["part"], conf["checksum"]):
            remove_quietly(conf["part"])
            return fail("the file's checksum doesn't match")
        final = place_file(conf["part"], conf["target"])
    except KeyboardInterrupt:               # paused or removed: the engine sent SIGINT
        return 130
    except OSError as e:
        return fail(e)
    say("%s-file] %s" % (tag, json.dumps(final)))
    return 0


def web_credentials(it):
    """Whether a web download carries cookies, extra headers or a login."""
    return urllib.parse.urlsplit(it.get("url", "")).scheme in ("http", "https") and bool(
        it.get("cookies") or it.get("headers") or it.get("opts", {}).get("user"))


def credential_headers(it):
    """A download's extra headers, with its login as an Authorization header."""
    extra = list(it.get("headers", []))
    opts = it.get("opts", {})
    if opts.get("user"):
        login = "%s:%s" % (opts["user"], it.get("password", ""))
        extra.append("Authorization: Basic " + base64.b64encode(login.encode()).decode())
    return extra


def aria2_started(it):
    """Whether aria2 already holds part of the file (its control file is
    there): our own fetch can't carry on from aria2's partial file."""
    path = it.get("path") or ""
    return bool(path) and inside(path, it.get("dir") or "") and is_file(path + ".aria2")


def runs_here(it):
    """Whether a helper the engine runs does the download (yt-dlp for videos,
    our own fetch for web files that need cookies or a login), not aria2."""
    return it["kind"] == "video" or it.get("engine") == "self"


def video_temp(it):
    """The download's own folder for yt-dlp's partial files."""
    return os.path.join(it["dir"], ".dlm-video-%s" % it["id"])


def stamp(path):
    """[path, device, inode] of a regular file, or zeros when there's none."""
    try:
        st = os.lstat(path)
    except OSError:
        return [path, 0, 0]
    return [path, st.st_dev, st.st_ino] if stat.S_ISREG(st.st_mode) else [path, 0, 0]


def is_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def owned_files(it):
    """What removing a download with its files may delete: the files its
    engine reported, each only if it is still the very file it wrote (device
    and inode noted when it finished), and the download's own partial data.
    Never anything found by its name alone. Returns (files, folders); a folder
    is (path, whole): a whole one is the download's alone, the others are
    removed only once they are empty."""
    folder = it.get("dir") or ""
    files, folders = [], []

    def ours(p):
        return bool(p) and os.path.isabs(p) and inside(p, folder)

    def unchanged(entry):
        p, dev, ino = (list(entry) + [0, 0])[:3]
        if not (ours(p) and dev and ino):
            return False
        try:
            st = os.lstat(p)
        except OSError:
            return False
        return stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == (dev, ino)

    tracked = it.get("files")
    listed = [e for e in tracked or [] if isinstance(e, list) and e and isinstance(e[0], str)]
    files += [e[0] for e in listed if unchanged(e)]
    kind, path = it["kind"], it.get("path") or ""
    if kind == "torrent":
        control = path + ".aria2" if ours(path) else ""
        if control and is_file(control):
            # Still downloading: every file aria2 listed for it is its own.
            files += [e[0] for e in listed if ours(e[0]) and is_file(e[0]) and e[0] not in files]
            files.append(control)
        if ours(path) and os.path.isdir(path) and not os.path.islink(path):
            folders.append((path, False))
    elif kind == "video":
        temp = video_temp(it)
        if ours(temp) and os.path.isdir(temp) and not os.path.islink(temp):
            folders.append((temp, True))
    else:
        if not path and it.get("name"):
            path = os.path.join(folder, it["name"])
        if ours(path):
            if it.get("engine") == "self":
                if it.get("partMade") and is_file(path + PART_SUFFIX):
                    files.append(path + PART_SUFFIX)
            elif is_file(path + ".aria2"):
                # Still downloading: aria2's control file says the file is its own.
                files += [p for p in (path, path + ".aria2") if is_file(p) and p not in files]
    return files, folders


def unrecorded(it):
    """The file of a download that finished before downloads kept a record of
    what it wrote. Nothing proves the file there now is the one it wrote, so
    removing the download keeps it; this names it so the user can decide."""
    if it.get("files") is not None or it.get("status") != "done":
        return ""
    path = it.get("path") or ""
    if not path and it.get("name") and it.get("dir"):
        path = os.path.join(it["dir"], it["name"])
    return path if is_file(path) else ""


def remove_folder(top, whole):
    """Remove a download's folder: all of it if it is the download's alone,
    else only the folders in it that are left empty."""
    if os.path.islink(top) or not os.path.isdir(top):
        return
    if whole:
        shutil.rmtree(top, ignore_errors=True)
        return
    for root, dirs, _ in os.walk(top, topdown=False):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                try:
                    os.rmdir(p)
                except OSError:
                    pass
    try:
        os.rmdir(top)
    except OSError:
        pass


def fs_type(path, mountinfo=None):
    """The filesystem type of the mount holding path, from /proc/self/mountinfo."""
    path = os.path.realpath(path)
    if mountinfo is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
                mountinfo = f.read()
        except OSError:
            return ""
    best, kind = -1, ""
    for line in mountinfo.splitlines():
        left, sep, right = line.partition(" - ")
        fields = left.split()
        if not sep or len(fields) < 5 or not right.split():
            continue
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
        if path == mount or mount == "/" or path.startswith(mount.rstrip("/") + "/"):
            if len(mount) >= best:
                best, kind = len(mount), right.split()[0]
    return kind


def free_bytes(folder):
    """Space this user may still fill in folder (or the nearest folder above it)."""
    while folder and not os.path.isdir(folder):
        up = os.path.dirname(folder)
        if up == folder:
            break
        folder = up
    st = os.statvfs(folder or "/")
    return st.f_bavail * st.f_frsize


def partial_on_disk(path):
    """Bytes a partial download already holds on the drive: on drives without
    holes that can be far more than what was downloaded. 0 unless aria2's
    control file says the file is ours."""
    try:
        if path and os.path.exists(path + ".aria2"):
            st = os.stat(path)
            if stat.S_ISREG(st.st_mode):
                return st.st_blocks * 512
        if path and is_file(path + PART_SUFFIX):
            return os.lstat(path + PART_SUFFIX).st_blocks * 512
    except OSError:
        pass
    return 0


def space_problem(folder, total, done=0, have=0):
    """Why a download of total bytes can't fit in folder, or "". done bytes of it
    are downloaded and have bytes are already taken on the drive."""
    if not total or total <= 0:
        return ""
    try:
        free = free_bytes(folder)
    except OSError:
        return ""
    need = max(0, total - max(0, done or 0, have or 0))
    if need + SPACE_MARGIN <= free:
        return ""
    return "Not enough space: needs %s, %s free on that drive" % (human_size(need), human_size(free))


def explain_error(code, message, path, log_text=""):
    """aria2's error for a download, in words; for the disk, with the cause from its log."""
    plain = DISK_ERRORS.get(str(code))
    if not plain:
        return (message or "aria2 error %s" % code)[:300]
    cause = ""
    for line in reversed((log_text or "").splitlines()):
        if path and path in line:
            m = re.search(r"cause: (.+)$", line)
            if m:
                cause = m.group(1).strip()
                break
    return ("%s: %s" % (plain, cause) if cause else plain)[:300]


def inside(path, folder):
    """Whether path names something in folder (or below it), links in the
    folders followed. The folder itself, "." and ".." never count."""
    base = os.path.basename(path or "")
    if not base or base in (".", "..") or not folder:
        return False
    try:
        parent = os.path.realpath(os.path.dirname(path))
        root = os.path.realpath(folder)
    except (OSError, ValueError):
        return False
    return parent == root or parent.startswith(root.rstrip(os.sep) + os.sep)


def top_entry(files, folder):
    """The file or folder aria2 made directly in folder for a torrent."""
    for f in files or []:
        p = f.get("path") or "" if isinstance(f, dict) else ""
        if not os.path.isabs(p):
            continue
        rel = os.path.relpath(os.path.normpath(p), os.path.normpath(folder))
        first = rel.split(os.sep)[0]
        if first and first not in (".", "..") and not rel.startswith(".." + os.sep):
            return os.path.join(os.path.normpath(folder), first)
    return ""


# ---------------------------------------------------------------------------
# aria2

class RpcError(Exception):
    pass


class Aria2:
    """One private aria2c, reachable on loopback with a random secret.

    The secret lives in a 0600 config file in our 0700 runtime folder, never
    on a command line, so other accounts can't read it from /proc.
    """

    KEYS = ["gid", "status", "totalLength", "completedLength", "downloadSpeed",
            "uploadSpeed", "connections", "numSeeders", "seeder", "errorCode",
            "errorMessage", "followedBy", "dir", "infoHash"]

    def __init__(self, binary):
        self.binary = binary
        self.proc = None
        self.port = 0
        self.secret = ""
        self.version = ""
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def log_tail(self, size=1 << 16):
        """The end of aria2's log, where it says why a write failed."""
        try:
            with open(os.path.join(RUNTIME_DIR, "aria2.log"), "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - size))
                return f.read().decode("utf-8", "replace")
        except OSError:
            return ""

    async def start(self, settings):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.secret = secrets.token_hex(24)
        conf = os.path.join(RUNTIME_DIR, "aria2.conf")
        lines = {
            "enable-rpc": "true", "rpc-listen-all": "false", "rpc-allow-origin-all": "false",
            "rpc-listen-port": str(self.port), "rpc-secret": self.secret,
            "rpc-max-request-size": "16M",
            "dir": os.path.expanduser(settings["dir"]),
            "continue": "false", "auto-file-renaming": "true", "allow-overwrite": "false",
            "content-disposition-default-utf8": "true", "file-allocation": "none",
            # Not a copy of every .torrent handed over in the download folder:
            # the engine keeps its own way back to each (torrentFile, url).
            "rpc-save-upload-metadata": "false",
            "max-concurrent-downloads": str(settings["maxActive"]),
            "max-overall-download-limit": str(settings["speedLimit"]),
            "max-overall-upload-limit": str(settings["uploadLimit"]),
            "split": str(settings["connections"]),
            "max-connection-per-server": str(min(16, settings["connections"])),
            "min-split-size": "%dM" % settings["minSplitMB"],
            "max-tries": str(settings["maxTries"]), "retry-wait": "5",
            "connect-timeout": "30", "timeout": "60", "disk-cache": "32M",
            "follow-torrent": "false", "follow-metalink": "false",
            "bt-save-metadata": "true", "seed-time": "0",
            "enable-dht": "true", "bt-detach-seed-only": "true",
            "summary-interval": "0", "console-log-level": "warn",
            "log-level": "warn", "log": os.path.join(RUNTIME_DIR, "aria2.log"),
            "check-certificate": "true", "remote-time": "true",
        }
        if settings["userAgent"]:
            lines["user-agent"] = settings["userAgent"]
        if settings["proxy"]:
            lines["all-proxy"] = settings["proxy"]
        write_private(conf, "".join("%s=%s\n" % kv for kv in lines.items()))
        self.proc = await asyncio.create_subprocess_exec(
            self.binary, "--conf-path=" + conf, "--stop-with-process=%d" % os.getpid(),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            await asyncio.sleep(0.05)
            if self.proc.returncode is not None:
                raise RuntimeError("aria2c exited with %s" % self.proc.returncode)
            try:
                self.version = (await self.call("aria2.getVersion"))["version"]
                break
            except (RpcError, OSError):
                continue
        else:
            raise RuntimeError("aria2c did not answer")
        log.info("aria2 %s on 127.0.0.1:%d", self.version, self.port)

    def alive(self):
        return self.proc is not None and self.proc.returncode is None

    def _post(self, payload):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/jsonrpc" % self.port, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=15) as r:
                return json.loads(r.read(64 << 20))
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read(1 << 20))
            except ValueError:
                raise RpcError("HTTP %d" % e.code)
            finally:
                e.close()

    async def _send(self, payload):
        loop = asyncio.get_running_loop()
        try:
            data = await loop.run_in_executor(None, self._post, payload)
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            raise RpcError(str(e))
        if "error" in data:
            raise RpcError(data["error"].get("message", "aria2 error"))
        return data.get("result")

    async def call(self, method, *params):
        return await self._send({"jsonrpc": "2.0", "id": "dlm", "method": method,
                                 "params": ["token:" + self.secret] + list(params)})

    async def multicall(self, calls):
        """[(method, params...)] → [result or RpcError]."""
        result = await self._send({
            "jsonrpc": "2.0", "id": "dlm", "method": "system.multicall",
            "params": [[{"methodName": c[0], "params": ["token:" + self.secret] + list(c[1:])}
                        for c in calls]]})
        return [r[0] if isinstance(r, list) else RpcError(r.get("message", "error")) for r in result or []]

    async def stop(self):
        if not self.alive():
            return
        try:
            await asyncio.wait_for(self.call("aria2.shutdown"), 3)
            await asyncio.wait_for(self.proc.wait(), 10)
        except Exception:
            self.proc.kill()


# ---------------------------------------------------------------------------
# The daemon

FINAL = ("done", "error", "stopped")
SECRET_FIELDS = ("cookies", "headers", "password")
RUNTIME_FIELDS = ("speed", "upSpeed", "conns", "eta", "pos", "pausing", "pauseTo", "spaceChecked")


class Daemon:
    def __init__(self):
        self.settings = clean_settings(read_json(SETTINGS_FILE, {}))
        self.items = {}
        self.seq = 0
        self.subs = set()
        self.pending = {}
        self.wake = asyncio.Event()
        self.snapshot_due = False
        self.save_due = False
        self.watching = None
        self.videos = {}
        # aria2 may answer a poll before an add it got at the same moment: a
        # download is lost only if its add was confirmed before the poll left.
        self.launching = set()
        self.added_at = {}
        self.clip_proc = None
        self.clip_last = ""
        self.clip_own = ""
        self.clip_at = 0
        self.browser_seen = read_json(os.path.join(DATA_DIR, "browser.json"), {}).get("seen", 0)
        self.after_done_task = None
        self.notify_running = 0
        self.stopping = False
        self.probe_gate = asyncio.Semaphore(4)
        self.aria2 = Aria2(find_tool("aria2c"))
        self.ytdlp = find_tool("yt-dlp")
        self.ffmpeg = find_tool("ffmpeg")
        self.ytdlp_version = ""

    # -- persistence -------------------------------------------------------

    def load_items(self):
        data = read_json(ITEMS_FILE, {})
        for it in data.get("items", []) if isinstance(data, dict) else []:
            if isinstance(it, dict) and isinstance(it.get("id"), str) and isinstance(it.get("url"), str):
                it.setdefault("kind", "file")
                it.setdefault("opts", {})
                it.setdefault("seq", 0)
                it.update(speed=0, upSpeed=0, conns=0, eta=-1, gid="")
                if it.get("status") == "seeding":
                    it["status"] = "done"
                self.items[it["id"]] = it
                self.seq = max(self.seq, as_int(it.get("seq"), 0))

    def save_items(self):
        payload = json.dumps({"version": 1, "items": [
            {k: v for k, v in it.items() if k not in RUNTIME_FIELDS}
            for it in self.items.values()]}, ensure_ascii=False)
        write_private(ITEMS_FILE, payload)
        self.save_due = False

    def save_settings(self):
        write_private(SETTINGS_FILE, json.dumps(self.settings, indent=2))

    def touch(self, save=True):
        """Something structural changed: tell the bar and remember it."""
        self.snapshot_due = True
        if save:
            self.save_due = True
        self.wake.set()

    # -- what the bar sees -------------------------------------------------

    def public(self, it):
        out = {k: v for k, v in it.items()
               if k not in SECRET_FIELDS and k not in ("opts", "pausing", "pauseTo", "torrentFile", "files")}
        opts = it.get("opts", {})
        out["connections"] = opts.get("connections", 0)
        out["limit"] = opts.get("speedLimit", 0)
        out["format"] = opts.get("format", "")
        out["checksum"] = opts.get("checksum", "")
        out["auth"] = bool(opts.get("user"))
        return out

    def global_state(self):
        down = sum(it.get("speed", 0) for it in self.items.values())
        up = sum(it.get("upSpeed", 0) for it in self.items.values())
        count = {}
        for it in self.items.values():
            count[it["status"]] = count.get(it["status"], 0) + 1
        return {"down": down, "up": up, "count": count, "limit": self.settings["speedLimit"]}

    def snapshot(self):
        pending = [{k: v for k, v in p.items() if k not in ("future",) + SECRET_FIELDS}
                   for p in self.pending.values()]
        return {"ev": "snapshot", "items": [self.public(it) for it in self.items.values()],
                "settings": self.settings, "global": self.global_state(), "pending": pending,
                "engine": {"aria2": self.aria2.version, "ytdlp": self.ytdlp_version,
                           "ffmpeg": bool(self.ffmpeg), "browserSeen": self.browser_seen,
                           "version": VERSION, "extensionId": extension_id(),
                           "extensionDir": EXTENSION_DIR,
                           "bridge": bridge_installed()},
                "categories": CATEGORIES}

    def progress(self):
        rows = []
        for it in self.items.values():
            if it["status"] in ("active", "queued", "paused", "seeding"):
                rows.append({k: it.get(k) for k in (
                    "id", "status", "done", "total", "speed", "upSpeed", "conns", "eta",
                    "name", "path", "seeds", "phase", "pos")})
        return {"ev": "progress", "items": rows, "global": self.global_state()}

    def broadcast(self, event):
        if not self.subs:
            return
        line = (json.dumps(event, ensure_ascii=False) + "\n").encode()
        for writer in list(self.subs):
            try:
                if writer.transport.get_write_buffer_size() > (8 << 20):
                    raise ConnectionError("subscriber too slow")
                writer.write(line)
            except (ConnectionError, RuntimeError, AttributeError):
                self.subs.discard(writer)
                try:
                    writer.close()
                except Exception:
                    pass

    # -- adding --------------------------------------------------------------

    def item_dir(self, category, wanted=""):
        if wanted:
            base = os.path.expanduser(wanted)
            if not os.path.isabs(base) or CONTROL.search(base):
                raise ValueError("the folder must be a full path")
            return os.path.normpath(base)
        base = os.path.normpath(os.path.expanduser(self.settings["dir"]))
        if self.settings["sortFolders"] and category in CATEGORY_FOLDERS:
            return os.path.join(base, CATEGORY_FOLDERS[category])
        return base

    async def probe(self, url, referer="", cookies="", ua="", extra=()):
        async with self.probe_gate:
            loop = asyncio.get_running_loop()
            look = loop.run_in_executor(
                None, probe_sync, url, referer, cookies, ua or self.settings["userAgent"],
                self.settings["proxy"], 12, tuple(extra))
            try:
                # A server that answers a byte at a time never trips the
                # per-read timeout; this frees the slot for other looks.
                return await asyncio.wait_for(look, PROBE_DEADLINE)
            except asyncio.TimeoutError:
                return {"ok": False, "error": "no answer in time", "sameHost": False}

    def next_seq(self):
        self.seq += 1
        return self.seq

    def blank_item(self, **fields):
        it = {
            "id": new_id(), "kind": "file", "url": "", "mirrors": [], "name": "", "named": False,
            "dir": "", "path": "", "category": "other", "status": "queued", "total": -1, "done": 0,
            "speed": 0, "upSpeed": 0, "conns": 0, "eta": -1, "error": "", "created": now(),
            "finished": 0, "source": "cli", "gid": "", "seq": self.next_seq(), "opts": {},
        }
        it.update(fields)
        return it

    async def add(self, req, source="panel"):
        raw = req.get("urls") or ([req["url"]] if req.get("url") else [])
        if isinstance(raw, str):
            raw = raw.split()
        if not isinstance(raw, list) or not raw:
            raise ValueError("no link given")
        urls, local_torrents = [], []
        for entry in raw[:MAX_URLS]:
            if not isinstance(entry, str) or not entry.strip():
                continue
            entry = entry.strip()
            if entry.startswith("file://"):
                entry = urllib.parse.unquote(urllib.parse.urlsplit(entry).path)
            if entry.startswith("/") and entry.lower().endswith(".torrent"):
                if source != "browser":     # a web page never names local files
                    local_torrents.append(entry)
                continue
            if source == "browser":
                # Links picked off a page are taken as they are: "[1-3]" in a
                # real address is not a batch, and one odd link shouldn't sink
                # the rest of the selection.
                try:
                    urls.append(check_url(entry))
                except ValueError:
                    pass
            else:
                for u in expand_batch(entry):
                    urls.append(check_url(u))
            if len(urls) > MAX_URLS:
                raise ValueError("more than %d links" % MAX_URLS)
        if not urls and not local_torrents:
            raise ValueError("no usable link")

        video = bool(req.get("video"))
        start = req.get("start", "now")
        if start not in ("now", "later", "paused"):
            start = "now"
        opts = {}
        if req.get("connections"):
            opts["connections"] = max(1, min(16, as_int(req["connections"], 16)))
        if req.get("speedLimit"):
            opts["speedLimit"] = max(0, as_int(req["speedLimit"], 0))
        referer = clean_header_value(req.get("referer", ""), 4096)
        if referer and urllib.parse.urlsplit(referer).scheme not in ("http", "https"):
            referer = ""
        if referer:
            opts["referer"] = referer
        ua = clean_header_value(req.get("userAgent", ""), 500)
        if ua:
            opts["userAgent"] = ua
        cookies = clean_cookies(req.get("cookies", ""))
        headers = [h for h in (clean_header_value(x, 8192) for x in (req.get("headers") or [])[:20])
                   if re.match(r"^[A-Za-z0-9-]{1,64}:\s?", h)]
        if req.get("user"):
            opts["user"] = clean_header_value(str(req["user"]), 256)
        password = clean_header_value(str(req.get("password", "")), 256)
        checksum = str(req.get("checksum", "")).strip().lower()
        if checksum:
            if not re.fullmatch(r"(md5|sha-1|sha-224|sha-256|sha-384|sha-512)=[0-9a-f]{32,128}", checksum):
                raise ValueError("checksum like sha-256=<hex>")
            opts["checksum"] = checksum
        if video:
            quality = str(req.get("format") or self.settings["videoQuality"])
            if quality not in VIDEO_QUALITIES:
                raise ValueError("unknown video quality")
            opts["format"] = quality
            opts["playlist"] = bool(req.get("playlist"))
        mirrors = [check_url(u) for u in (req.get("mirrors") or [])[:16] if isinstance(u, str)]

        single = len(urls) + len(local_torrents) == 1
        wanted_name = safe_name(req.get("name", "")) if single else ""
        category = req.get("category") if req.get("category") in CATEGORIES else ""
        size_hint = as_int(req.get("size"), -1)
        status = "later" if start == "later" else "queued"

        made = []
        for url in urls:
            kind = "video" if video else ("torrent" if is_torrent(url) else "file")
            name = wanted_name or ("" if kind == "video" else name_from_url(url))
            size = size_hint if single else -1
            probed = False
            if kind == "file" and not wanted_name and len(urls) <= 5 and req.get("probe", True) \
                    and url.startswith("http"):
                info = await self.probe(url, referer, cookies, ua)
                if info.get("ok") and info.get("name"):
                    name, probed = info["name"], True
                    if info.get("size", -1) >= 0:
                        size = info["size"]
            cat = category or category_of(name, kind, opts.get("format") == "audio")
            it = self.blank_item(kind=kind, url=url, mirrors=mirrors, name=name, named=bool(wanted_name or probed),
                                 dir=self.item_dir(cat, req.get("dir", "")), category=cat,
                                 status=status, total=size, source=source, opts=dict(opts))
            if cookies:
                it["cookies"] = cookies
            if headers:
                it["headers"] = headers
            if password:
                it["password"] = password
            self.items[it["id"]] = it
            made.append(it)
        for path in local_torrents:
            real = os.path.realpath(os.path.expanduser(path))
            if not os.path.isfile(real) or os.path.getsize(real) > (32 << 20):
                raise ValueError("can't read that .torrent file")
            cat = category or "other"
            it = self.blank_item(kind="torrent", url="file://" + real, name=safe_name(os.path.basename(real)[:-8]),
                                 dir=self.item_dir(cat, req.get("dir", "")), category=cat, status=status,
                                 source=source, opts=dict(opts), torrentFile=real)
            self.items[it["id"]] = it
            made.append(it)
        for it in made:
            os.makedirs(it["dir"], exist_ok=True)
            if it["status"] == "queued":
                await self.launch(it, paused=(start == "paused"))
        self.trim()
        self.touch()
        log.info("added %d (%s) from %s", len(made), ",".join(sorted({it["kind"] for it in made})), source)
        return made

    def trim(self):
        extra = len(self.items) - MAX_ITEMS
        if extra > 0:
            finished = [it for it in self.items.values() if it["status"] in FINAL]
            for it in sorted(finished, key=lambda i: i.get("finished") or i["created"])[:extra]:
                del self.items[it["id"]]

    def aria2_options(self, it, paused=False, resume=False):
        s = self.settings
        o = {"gid": it["gid"]}
        opts = it.get("opts", {})
        o["dir"] = it["dir"]
        if it["kind"] == "file":
            path = self.target_path(it) if resume and it.get("path") else ""
            if path and os.path.dirname(path) == os.path.normpath(it["dir"]) \
                    and safe_name(os.path.basename(path)) == os.path.basename(path):
                o["out"] = os.path.basename(path)
            elif it.get("name") and (it.get("named") or "." in it["name"]):
                o["out"] = it["name"]
        if it["kind"] == "file" and fs_type(it["dir"]) in NO_HOLES:
            o["stream-piece-selector"] = "inorder"
        conns = as_int(opts.get("connections") or s["connections"], 16)
        o["split"] = str(conns)
        o["max-connection-per-server"] = str(min(16, conns))
        o["min-split-size"] = "%dM" % s["minSplitMB"]
        o["max-tries"] = str(s["maxTries"])
        o["continue"] = "true" if resume else "false"
        if opts.get("speedLimit"):
            o["max-download-limit"] = str(opts["speedLimit"])
        ua = opts.get("userAgent") or s["userAgent"]
        if ua:
            o["user-agent"] = ua
        if opts.get("referer"):
            o["referer"] = opts["referer"]
        # Never cookies, extra headers or a web login: aria2 sends them on to
        # any host a redirect names. A web file that needs them is fetched
        # here (run_fetch), and so is a .torrent behind them (fetch_small).
        if opts.get("user") and urllib.parse.urlsplit(it["url"]).scheme in ("ftp", "sftp"):
            o["ftp-user"] = opts["user"]
            o["ftp-passwd"] = it.get("password", "")
        if opts.get("checksum"):
            o["checksum"] = opts["checksum"]
        if it["kind"] == "torrent":
            o["follow-torrent"] = "true"
            o["seed-ratio"] = str(s["seedRatio"])
            o["seed-time"] = "0" if s["seedRatio"] <= 0 else "1440"
        if s["proxy"]:
            o["all-proxy"] = s["proxy"]
        if paused:
            o["pause"] = "true"
        return o

    async def launch(self, it, paused=False, resume=False):
        """Hand an item to its engine."""
        it["error"] = ""
        if it["kind"] == "file" and not it.get("engine") and web_credentials(it):
            # Begun by aria2 before downloads were told apart: it carries on
            # there, without the cookies and login, rather than start over.
            it["engine"] = "aria2" if aria2_started(it) else await self.pick_engine(it)
        if runs_here(it):
            it["status"] = "paused" if paused else "queued"
            self.wake.set()
            return
        if paused:
            # Checked when it starts: a paused download stays paused, even
            # if the drive filled up meanwhile.
            problem, it["spaceChecked"] = "", False
        else:
            problem = space_problem(it["dir"], it.get("total", -1), it.get("done", 0),
                                    partial_on_disk(self.target_path(it)))
            it["spaceChecked"] = it.get("total", -1) > 0
        if problem:
            it["status"], it["error"], it["gid"], it["finished"] = "error", problem, "", now()
            log.info("%s: not started, %s", it["id"], problem)
            self.notify_failed(it)
            self.wake.set()
            return
        it["gid"] = new_gid()
        options = self.aria2_options(it, paused=paused, resume=resume)
        self.launching.add(it["id"])
        try:
            if it.get("torrentFile"):
                with open(it["torrentFile"], "rb") as f:
                    data = base64.b64encode(f.read(32 << 20)).decode()
                await self.aria2.call("aria2.addTorrent", data, [], options)
            elif it["kind"] == "torrent" and web_credentials(it):
                await self.aria2.call("aria2.addTorrent", await self.fetch_small(it), [], options)
            else:
                await self.aria2.call("aria2.addUri", [it["url"]] + it.get("mirrors", []), options)
            it["status"] = "paused" if paused else "queued"
        except (RpcError, OSError) as e:
            it["status"], it["error"], it["gid"] = "error", str(e)[:300], ""
            it["finished"] = now()
        finally:
            self.launching.discard(it["id"])
            self.added_at[it["id"]] = asyncio.get_running_loop().time()
        self.wake.set()

    async def pick_engine(self, it):
        """Who downloads a web file that came with cookies, extra headers or
        a login. aria2 would send them on to any host a redirect names, so it
        never gets them: if the server hands out the same file without them,
        aria2 fetches it bare; if not, our own fetch does, deciding about
        each redirect as it comes (open_checked). Decided once per download."""
        opts = it.get("opts", {})
        referer, ua = opts.get("referer", ""), opts.get("userAgent", "")
        with_them, bare = await asyncio.gather(
            self.probe(it["url"], referer, it.get("cookies", ""), ua, credential_headers(it)),
            self.probe(it["url"], referer, "", ua))
        same = bool(with_them.get("ok") and bare.get("ok") and with_them.get("size", -1) > 0
                    and bare.get("size") == with_them.get("size")
                    and bare.get("page") == with_them.get("page"))
        log.info("%s: %s", it["id"], "comes the same without its cookies and login; aria2 gets it without them"
                 if same else "needs its cookies or login; fetched here, every redirect checked")
        return "aria2" if same else "self"

    async def fetch_small(self, it, cap=32 << 20):
        """A .torrent that needs cookies or a login, fetched with every
        redirect checked (open_checked), as base64 for aria2.addTorrent."""
        opts = it.get("opts", {})

        def get():
            try:
                with open_checked(it["url"], it.get("cookies", ""), credential_headers(it),
                                  opts.get("referer", ""), opts.get("userAgent") or self.settings["userAgent"],
                                  self.settings["proxy"], 30) as resp:
                    data = resp.read(cap + 1)
            except (OSError, ValueError, http.client.HTTPException) as e:
                raise FetchError("couldn't get the .torrent: %s" % (getattr(e, "reason", None) or e))
            if len(data) > cap:
                raise FetchError("the .torrent is too big")
            return base64.b64encode(data).decode()

        return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, get), 120)

    # -- the engines report back ---------------------------------------------

    async def poll(self):
        managed = [it for it in self.items.values()
                   if it["kind"] != "video" and it["gid"] and it["status"] in ("active", "queued", "paused", "seeding")]
        if not managed or not self.aria2.alive():
            return
        sent = asyncio.get_running_loop().time()
        try:
            active, waiting, stopped = await self.aria2.multicall([
                ("aria2.tellActive", Aria2.KEYS),
                ("aria2.tellWaiting", 0, 1000, Aria2.KEYS),
                ("aria2.tellStopped", 0, 1000, Aria2.KEYS)])
        except RpcError as e:
            log.warning("aria2 poll failed: %s", e)
            return
        seen = {}
        for group in (active, waiting, stopped):
            if isinstance(group, list):
                for st in group:
                    seen[st["gid"]] = st
        positions = {st["gid"]: i for i, st in enumerate(waiting if isinstance(waiting, list) else [])}
        need_files = []
        changed = False
        for it in managed:
            st = seen.get(it["gid"])
            if st is None:
                if it["id"] in self.launching or self.added_at.get(it["id"], 0) >= sent:
                    continue        # added while this poll was on its way
                if it["status"] in ("active", "queued", "paused"):
                    log.warning("aria2 lost %s, adding it again", it["id"])
                    await self.launch(it, paused=it["status"] == "paused", resume=bool(it.get("path")))
                    changed = True
                continue
            if st.get("followedBy") and st.get("status") in ("complete", "removed", "error", "active"):
                # A magnet's metadata or a .torrent file is in; the real download follows.
                old = it["gid"]
                it["gid"] = st["followedBy"][0]
                it["status"] = "queued"
                it["spaceChecked"] = False      # the real size is known only now
                try:
                    await self.aria2.call("aria2.removeDownloadResult", old)
                except RpcError:
                    pass
                changed = True
                continue
            total = as_int(st.get("totalLength"), 0)
            it["total"] = total if total > 0 else it.get("total", -1)
            if total > 0 and not it.get("spaceChecked") and st.get("status") in ("active", "waiting"):
                it["spaceChecked"] = True
                problem = space_problem(it["dir"], total, as_int(st.get("completedLength"), 0),
                                        partial_on_disk(self.target_path(it)))
                if problem:
                    try:
                        await self.aria2.call("aria2.forceRemove", it["gid"])
                    except RpcError:
                        pass
                    it["status"], it["error"], it["finished"] = "error", problem, now()
                    log.info("%s: stopped, %s", it["id"], problem)
                    await self.forget_gid(it)
                    self.notify_failed(it)
                    changed = True
                    continue
            # aria2 keeps reporting the last speed of a paused or waiting
            # download; only a running one moves bytes. And a download re-added
            # after a restart reads 0 bytes until it starts again and loads its
            # control file, so keep the progress we saved meanwhile.
            running = st.get("status") == "active"
            done = as_int(st.get("completedLength"), 0)
            if running or done > 0 or not it.get("path"):
                it["done"] = done
            it["speed"] = as_int(st.get("downloadSpeed"), 0) if running else 0
            it["upSpeed"] = as_int(st.get("uploadSpeed"), 0) if running else 0
            it["conns"] = as_int(st.get("connections"), 0) if running else 0
            it["seeds"] = as_int(st.get("numSeeders"), 0) if it["kind"] == "torrent" else 0
            it["eta"] = int((it["total"] - it["done"]) / it["speed"]) \
                if it["speed"] > 0 and it["total"] > 0 else -1
            it["pos"] = positions.get(it["gid"], -1)
            status = st["status"]
            if status == "active":
                seeding = st.get("seeder") == "true" and it["kind"] == "torrent" \
                    and it["total"] > 0 and it["done"] >= it["total"]
                new = "seeding" if seeding else "active"
                if new != it["status"]:
                    if new == "seeding":
                        if not it.get("path"):
                            await self.learn_path(it)
                        await self.finished(it, seeding=True)
                    it["status"] = new
                    changed = True
                if not it.get("path"):
                    need_files.append(it)
            elif status == "waiting":
                if it["status"] != "queued":
                    it["status"], changed = "queued", True
            elif status == "paused":
                if it["status"] != "paused":
                    it["status"], changed = "paused", True
            elif status == "complete":
                if not it.get("path"):
                    await self.learn_path(it)
                if it["status"] == "seeding":
                    it["status"] = "done"
                else:
                    await self.finished(it)
                await self.forget_gid(it)
                changed = True
            elif status == "error":
                if not it.get("path"):
                    await self.learn_path(it)
                it["status"] = "error"
                code = st.get("errorCode", "")
                it["error"] = explain_error(code, st.get("errorMessage"), self.target_path(it),
                                            self.aria2.log_tail() if code in DISK_ERRORS else "")
                it["finished"] = now()
                await self.forget_gid(it)
                self.notify_failed(it)
                changed = True
            elif status == "removed":
                if it["status"] in ("active", "queued"):
                    it["status"] = "stopped"
                    changed = True
                await self.forget_gid(it)
        for it in need_files[:10]:
            await self.learn_path(it)
            if it.get("path"):
                changed = True
        if changed:
            self.touch()

    async def learn_path(self, it):
        if not it.get("gid"):
            return
        try:
            status = await self.aria2.call("aria2.tellStatus", it["gid"], ["files", "bittorrent", "dir"])
        except RpcError:
            return
        info = (status.get("bittorrent") or {}).get("info") or {}
        if info.get("name"):
            it["name"] = safe_name(info["name"]) or it["name"]
            # Never from the torrent's own name: that is the sender's to choose.
            top = top_entry(status.get("files"), it["dir"])
            if top and inside(top, it["dir"]):
                it["path"] = top
            it["files"] = [[f["path"], 0, 0] for f in (status.get("files") or [])[:MAX_TRACKED]
                           if isinstance(f, dict) and os.path.isabs(f.get("path") or "")
                           and inside(f["path"], it["dir"])]
            if it["category"] == "other":
                biggest = max(status.get("files") or [{}], key=lambda f: as_int(f.get("length"), 0))
                it["category"] = category_of(biggest.get("path", ""))
            return
        files = status.get("files") or []
        if files and files[0].get("path") and not files[0]["path"].startswith("[METADATA]") \
                and inside(files[0]["path"], it["dir"]):
            it["path"] = files[0]["path"]
            it["name"] = safe_name(os.path.basename(files[0]["path"])) or it["name"]
            if it["category"] == "other":
                it["category"] = category_of(it["name"])

    async def forget_gid(self, it):
        gid, it["gid"] = it["gid"], ""
        it["speed"] = it["upSpeed"] = it["conns"] = 0
        it["eta"] = -1
        if gid:
            try:
                await self.aria2.call("aria2.removeDownloadResult", gid)
            except RpcError:
                pass

    async def finished(self, it, seeding=False):
        it["status"] = "seeding" if seeding else "done"
        it["finished"] = now()
        it["speed"], it["eta"] = 0, -1
        if it.get("total", -1) > 0:
            it["done"] = it["total"]
        # What it wrote, as its engine reported it, so removing it with its
        # files can check each is still the same file (owned_files).
        paths = [e[0] for e in it.get("files") or [] if isinstance(e, list) and e]
        if it["kind"] not in ("torrent", "video") and it.get("path"):
            paths = [it["path"]]
        it["files"] = [stamp(p) for p in paths[:MAX_TRACKED] if inside(p, it["dir"])]
        for secret in SECRET_FIELDS:
            it.pop(secret, None)
        log.info("finished %s", it["id"])
        if self.settings["notify"]:
            asyncio.create_task(self.notify_done(it))
        self.check_after_done()

    # -- yt-dlp ---------------------------------------------------------------

    def ytdlp_options(self, name, private):
        """Options that may hold an address, a login or a token go in a 0600
        file, not on the command line, which other users can read in /proc."""
        lines = ["%s %s" % (opt, shlex.quote(value)) for opt, value in private if value]
        if self.settings["proxy"]:
            lines.append("--proxy %s" % shlex.quote(self.settings["proxy"]))
        if not lines:
            return []
        conf = os.path.join(RUNTIME_DIR, name)
        write_private(conf, "\n".join(lines) + "\n")
        return ["--config-locations", conf]

    def video_argv(self, it, mark):
        """yt-dlp's command line for an item. Its lines we read start with
        [dlm-<mark>, a random mark per run, and carry titles and paths as JSON,
        so a title with a line break in it can't pose as one of them."""
        opts = it.get("opts", {})
        quality = opts.get("format") or "best"
        tag = "[dlm-%s" % mark
        argv = [self.ytdlp, "--newline", "--no-colors", "--progress", "--no-mtime",
                "--concurrent-fragments", "8", "-P", it["dir"], "-P", "temp:" + video_temp(it),
                "-o", "%(title).150B [%(id)s].%(ext)s",
                "--progress-template",
                "download:" + tag + "] %(progress.status)s|%(progress.downloaded_bytes)s|"
                "%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|"
                "%(progress.speed)s|%(progress.eta)s|%(info.playlist_index)s|%(info.n_entries)s",
                "--print", "before_dl:" + tag + "-title] %(title)j",
                "--print", "after_move:" + tag + "-file] %(filepath)j"]
        argv += ["--yes-playlist"] if opts.get("playlist") else ["--no-playlist"]
        if quality == "audio":
            argv += ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
        elif not self.ffmpeg:
            argv += ["-f", "b" if quality == "best" else "b[height<=%s]/b" % quality]
        elif quality == "best":
            argv += ["-f", "bv*+ba/b"]
        else:
            argv += ["-f", "bv*[height<=%s]+ba/b[height<=%s]/b" % (quality, quality)]
        limit = opts.get("speedLimit") or self.settings["speedLimit"]
        if limit:
            argv += ["-r", str(limit)]
        if self.settings["videoCookies"]:
            argv += ["--cookies-from-browser", self.settings["videoCookies"]]
        argv += self.ytdlp_options("ytdlp-%s.conf" % it["id"], [("--referer", opts.get("referer", ""))])
        # The link itself comes on stdin.
        argv += ["--batch-file", "-"]
        return argv

    def running_helpers(self, video):
        return sum(1 for iid, p in self.videos.items()
                   if (p is None or p.returncode is None)
                   and (self.items.get(iid, {}).get("kind") == "video") == video)

    async def start_videos(self):
        """Start what helpers download (videos, and web files fetched here),
        each up to its limit."""
        queued = sorted((it for it in self.items.values()
                         if runs_here(it) and it["status"] == "queued" and it["id"] not in self.videos),
                        key=lambda i: i["seq"])
        videos = [it for it in queued if it["kind"] == "video"]
        files = [it for it in queued if it["kind"] != "video"]
        if videos and not self.ytdlp:
            for it in videos:
                it["status"], it["error"] = "error", "yt-dlp is not installed"
            self.touch()
            videos = []
        for it in videos[:max(0, self.settings["videoActive"] - self.running_helpers(True))]:
            self.videos[it["id"]] = None
            asyncio.create_task(self.run_video(it))
        in_aria2 = sum(1 for i in self.items.values() if i["gid"] and i["status"] == "active")
        for it in files[:max(0, self.settings["maxActive"] - self.running_helpers(False) - in_aria2)]:
            self.videos[it["id"]] = None
            asyncio.create_task(self.run_fetch(it))

    async def run_child(self, it, make_argv, conf, stdin, on_line, what):
        """Run a helper for an item (yt-dlp, or our own fetch) and follow it:
        on_line gets each line it prints, and its last "ERROR:" line becomes
        the item's error if it fails."""
        try:
            os.makedirs(it["dir"], exist_ok=True)
            proc = await asyncio.create_subprocess_exec(
                *make_argv(), stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True, limit=1 << 20)
            if stdin:
                proc.stdin.write(stdin)
                await proc.stdin.drain()
                proc.stdin.close()
        except (OSError, ConnectionError) as e:
            remove_quietly(conf)
            self.videos.pop(it["id"], None)
            it["status"], it["error"], it["finished"] = "error", str(e)[:300], now()
            self.touch()
            return
        self.videos[it["id"]] = proc
        it["status"], it["error"], it["phase"] = "active", "", ""
        self.touch()
        errors = []

        async def read_err():
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if text:
                    errors.append(text[:300])
                    del errors[:-8]

        err_task = asyncio.create_task(read_err())
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            on_line(line.decode("utf-8", "replace").rstrip("\n"))
        await proc.wait()
        await err_task
        remove_quietly(conf)
        self.videos.pop(it["id"], None)
        it["speed"], it["conns"], it["eta"] = 0, 0, -1
        if it.get("pausing"):
            it["status"] = it.get("pauseTo", "paused")
        elif it["status"] == "stopped":
            pass
        elif proc.returncode == 0:
            await self.finished(it)
        else:
            it["status"] = "error"
            it["finished"] = now()
            message = next((e for e in reversed(errors) if e.startswith("ERROR:")),
                           errors[-1] if errors else "")
            it["error"] = (message[6:].strip() if message.startswith("ERROR:") else message) or \
                "%s stopped with code %s" % (what, proc.returncode)
            self.notify_failed(it)
        it.pop("pausing", None)
        it.pop("pauseTo", None)
        self.touch()

    async def run_video(self, it):
        mark = secrets.token_hex(8)
        tag = "[dlm-%s" % mark
        conf = os.path.join(RUNTIME_DIR, "ytdlp-%s.conf" % it["id"])

        def make_argv():
            temp = video_temp(it)
            if os.path.islink(temp):
                raise OSError("%s is a link" % temp)
            os.makedirs(temp, mode=0o700, exist_ok=True)
            return self.video_argv(it, mark)

        def num(v):
            try:
                return float(v)
            except ValueError:
                return -1

        def on_line(text):
            if text.startswith(tag + "] "):
                f = text[len(tag) + 2:].split("|")
                if len(f) < 8:
                    return
                got, total, estimate, speed, eta = (num(x) for x in f[1:6])
                total = total if total > 0 else estimate
                it["done"] = int(max(0, got))
                it["total"] = int(total) if total > 0 else -1
                it["speed"] = int(max(0, speed))
                it["eta"] = int(eta) if eta >= 0 else -1
                it["conns"] = 1
                if f[6] not in ("NA", "None", "") and f[7] not in ("NA", "None", ""):
                    it["phase"] = "%s/%s" % (f[6], f[7])
            elif text.startswith(tag + "-title] "):
                title = safe_name(json_text(text[len(tag) + 8:]))
                if title and not it.get("named"):
                    it["name"] = title
                    self.touch(save=True)
            elif text.startswith(tag + "-file] "):
                path = json_text(text[len(tag) + 7:])
                if os.path.isabs(path) and inside(path, it["dir"]):
                    it["path"] = path
                    it["name"] = safe_name(os.path.basename(path)) or it["name"]
                    files = it.setdefault("files", [])
                    if len(files) < MAX_TRACKED and path not in [e[0] for e in files]:
                        files.append([path, 0, 0])
                    if os.path.isfile(path):
                        it["total"] = it["done"] = os.path.getsize(path)

        await self.run_child(it, make_argv, conf, (it["url"] + "\n").encode(), on_line, "yt-dlp")
        if it["status"] == "done":
            remove_folder(video_temp(it), True)

    async def run_fetch(self, it):
        """A web file whose cookies, extra headers or login aria2 can't be
        trusted with: our own fetch (dlm.py _fetch) gets it, checking every
        redirect (open_checked)."""
        target = os.path.join(it["dir"], safe_name(it.get("name", "")) or "download")
        problem = "" if inside(target, it["dir"]) else "the file's name leads out of its folder"
        problem = problem or space_problem(it["dir"], it.get("total", -1), it.get("done", 0),
                                           partial_on_disk(target))
        if problem:
            self.videos.pop(it["id"], None)
            it["status"], it["error"], it["finished"] = "error", problem, now()
            log.info("%s: not started, %s", it["id"], problem)
            self.notify_failed(it)
            self.touch()
            return
        mark = secrets.token_hex(8)
        tag = "[dlm-%s" % mark
        conf = os.path.join(RUNTIME_DIR, "fetch-%s.json" % it["id"])
        opts, s = it.get("opts", {}), self.settings

        def make_argv():
            # The cookies and login go in a 0600 file, never on a command line.
            write_private(conf, json.dumps({
                "mark": mark, "url": it["url"], "target": target, "part": target + PART_SUFFIX,
                "fresh": not it.get("partMade"), "cookies": it.get("cookies", ""),
                "headers": credential_headers(it), "referer": opts.get("referer", ""),
                "userAgent": opts.get("userAgent") or s["userAgent"], "proxy": s["proxy"],
                "limit": opts.get("speedLimit") or s["speedLimit"], "tries": s["maxTries"],
                "checksum": opts.get("checksum", "")}))
            return [sys.executable, "-I", "-B", os.path.abspath(__file__), "_fetch", conf]

        def on_line(text):
            if text.startswith(tag + "] "):
                f = text[len(tag) + 2:].split("|")
                if len(f) < 3:
                    return
                done, total, speed = (as_int(x, -1) for x in f[:3])
                it["done"] = max(0, done)
                if total > 0:
                    it["total"] = total
                it["speed"] = max(0, speed)
                it["eta"] = int((it["total"] - it["done"]) / it["speed"]) \
                    if it["speed"] > 0 and it.get("total", -1) > 0 else -1
                it["conns"] = 1
            elif text == tag + "-part]":
                it["partMade"] = True
                self.touch(save=True)
            elif text.startswith(tag + "-file] "):
                path = json_text(text[len(tag) + 7:])
                if os.path.isabs(path) and inside(path, it["dir"]):
                    it["path"] = path
                    it["name"] = safe_name(os.path.basename(path)) or it["name"]
                    it["partMade"] = False

        await self.run_child(it, make_argv, conf, None, on_line, "the download")

    def stop_video(self, it, to="paused"):
        proc = self.videos.get(it["id"])
        if proc is not None and proc.returncode is None:
            it["pausing"] = to != "stopped"
            it["pauseTo"] = to
            if to == "stopped":
                it["status"] = "stopped"
            try:
                os.killpg(proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            asyncio.get_running_loop().call_later(8, self._kill_video, proc)
        else:
            it["status"] = to

    @staticmethod
    def _kill_video(proc):
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    async def formats(self, url):
        if not self.ytdlp:
            raise ValueError("yt-dlp is not installed")
        url = check_url(url)
        argv = [self.ytdlp, "-J", "--no-playlist", "--no-warnings", "--flat-playlist"]
        if self.settings["videoCookies"]:
            argv += ["--cookies-from-browser", self.settings["videoCookies"]]
        conf_name = "ytdlp-look-%s.conf" % secrets.token_hex(6)
        argv += self.ytdlp_options(conf_name, [])
        proc = await asyncio.create_subprocess_exec(
            *argv, "--batch-file", "-", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=64 << 20)
        try:
            out, err = await asyncio.wait_for(proc.communicate((url + "\n").encode()), 90)
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise ValueError("the site took too long to answer")
        finally:
            remove_quietly(os.path.join(RUNTIME_DIR, conf_name))
        if proc.returncode != 0 or not out or len(out) > (64 << 20):
            lines = [l for l in err.decode("utf-8", "replace").splitlines() if l.startswith("ERROR:")]
            raise ValueError((lines[-1][6:].strip() if lines else "yt-dlp can't read this page")[:300])
        info = json.loads(out)
        fmts = [f for f in info.get("formats") or [] if isinstance(f, dict)]

        def size(f):
            return as_int(f.get("filesize") or f.get("filesize_approx"), 0)
        audio = max([size(f) for f in fmts if f.get("vcodec") == "none"] or [0])
        sizes = {}
        for f in fmts:
            h = f.get("height")
            if isinstance(h, int) and h > 0 and f.get("vcodec") not in (None, "none"):
                total = size(f) + (audio if f.get("acodec") in (None, "none") else 0)
                sizes[h] = max(sizes.get(h, 0), total)
        heights = sorted(sizes, reverse=True)
        choices = [{"id": "best", "height": heights[0] if heights else 0,
                    "size": sizes[heights[0]] if heights else 0}]
        for q in VIDEO_QUALITIES:
            if q.isdigit():
                fits = [h for h in heights if h <= int(q)]
                if fits and fits[0] > int(q) * 0.6 and (not heights or int(q) < heights[0] or fits[0] == heights[0]):
                    if fits[0] != choices[0]["height"] or q != str(fits[0]):
                        choices.append({"id": q, "height": fits[0], "size": sizes[fits[0]]})
        seen, unique = set(), []
        for c in choices:
            if c["id"] not in seen:
                seen.add(c["id"])
                unique.append(c)
        unique.append({"id": "audio", "height": 0, "size": audio})
        entries = info.get("entries")
        return {"title": safe_name(str(info.get("title") or ""))[:200] or name_from_url(url),
                "uploader": str(info.get("uploader") or info.get("channel") or "")[:120],
                "duration": as_int(info.get("duration"), 0),
                "playlist": info.get("_type") == "playlist",
                "entries": len(entries) if isinstance(entries, list) else 0,
                "formats": unique[:10]}

    # -- notifications -----------------------------------------------------

    async def notify(self, summary, body, actions=(), icon="folder-download"):
        if not shutil.which("notify-send"):
            return ""
        if self.notify_running >= 12:
            return ""           # a flood of them helps no one
        argv = ["notify-send", "--app-name=Downloads", "--icon=" + icon]
        if actions and self.notify_running < 6:
            argv += ["--action=%s=%s" % a for a in actions]
        else:
            actions = ()
        argv += ["--", summary, markup_escape(body)]
        self.notify_running += 1
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), 900 if actions else 10)
            except asyncio.TimeoutError:
                proc.kill()
                return ""
            return out.decode("utf-8", "replace").strip()
        except OSError:
            return ""
        finally:
            self.notify_running -= 1

    async def notify_done(self, it):
        name = it.get("name") or name_from_url(it["url"]) or "download"
        body = "%s · %s" % (name, human_size(it["total"])) if it.get("total", 0) > 0 else name
        # A program is never one click from running.
        choices = [("reveal", "Show in folder")] if it.get("category") == "programs" \
            else [("open", "Open"), ("reveal", "Show in folder")]
        action = await self.notify("Download complete", body, choices)
        if action == "open":
            self.open_path(it)
        elif action == "reveal":
            self.reveal(it)

    def notify_failed(self, it):
        if not self.settings["notify"]:
            return
        name = it.get("name") or name_from_url(it["url"]) or "download"
        asyncio.create_task(self.notify("Download failed", "%s\n%s" % (name, it.get("error", "")),
                                        icon="dialog-error"))

    # -- files --------------------------------------------------------------

    @staticmethod
    def target_path(it):
        """Where the download is, or "" when that isn't inside its folder."""
        folder = it.get("dir") or ""
        path = it.get("path") or (os.path.join(folder, it["name"]) if it.get("name") and folder else "")
        return path if path and inside(path, folder) else ""

    def open_path(self, it):
        path = self.target_path(it)
        if path and os.path.exists(path):
            spawn(["xdg-open", path])

    def reveal(self, it):
        path = self.target_path(it)
        if path and os.path.exists(path) and shutil.which("busctl"):
            uri = "file://" + urllib.parse.quote(path)
            spawn(["busctl", "--user", "call", "org.freedesktop.FileManager1",
                   "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1",
                   "ShowItems", "ass", "1", uri, ""])
            return
        folder = os.path.dirname(path) if path else it["dir"]
        if os.path.isdir(folder):
            spawn(["xdg-open", folder])

    def delete_files(self, it):
        """Remove what this download wrote, and nothing else (owned_files)."""
        files, folders = owned_files(it)
        for p in files:
            try:
                os.unlink(p)
            except FileNotFoundError:
                pass
            except OSError as e:
                log.warning("can't delete a file of %s: %s", it["id"], e.strerror)
        for top, whole in folders:
            remove_folder(top, whole)

    # -- commands from the bar, the CLI and the browser ----------------------

    def pick(self, req):
        ids = req.get("ids", req.get("id"))
        if ids == "all":
            return list(self.items.values())
        if isinstance(ids, str):
            ids = [ids]
        if not isinstance(ids, list):
            raise ValueError("ids missing")
        found = [self.items[i] for i in ids if isinstance(i, str) and i in self.items]
        if not found:
            raise ValueError("no such download")
        return found

    async def do_pause(self, items):
        for it in items:
            if it["status"] in ("active", "queued"):
                if runs_here(it):
                    self.stop_video(it, "paused")
                    if it["id"] not in self.videos:
                        it["status"] = "paused"
                elif it["gid"]:
                    try:
                        await self.aria2.call("aria2.forcePause", it["gid"])
                        it["status"] = "paused"
                    except RpcError:
                        pass
                else:
                    it["status"] = "paused"
            elif it["status"] == "later":
                it["status"] = "paused"
            it["speed"] = it["conns"] = 0
            it["eta"] = -1

    async def do_resume(self, items, from_schedule=False):
        for it in items:
            if it["status"] not in ("paused", "later", "error", "stopped"):
                continue
            it["sched"] = from_schedule
            if runs_here(it):
                it["status"], it["error"] = "queued", ""
            elif it["gid"] and it["status"] == "paused":
                try:
                    await self.aria2.call("aria2.unpause", it["gid"])
                    it["status"] = "queued"
                except RpcError:
                    await self.launch(it, resume=bool(it.get("path")))
            else:
                await self.launch(it, resume=bool(it.get("path")))
        self.wake.set()

    async def do_remove(self, items, delete_files=False):
        for it in items:
            if runs_here(it):
                if it["id"] in self.videos:
                    proc = self.videos.get(it["id"])
                    self.stop_video(it, "stopped")
                    if proc is not None:
                        try:
                            await asyncio.wait_for(proc.wait(), 10)
                        except asyncio.TimeoutError:
                            pass
            elif it["gid"]:
                try:
                    await self.aria2.call("aria2.forceRemove", it["gid"])
                    for _ in range(50):
                        st = await self.aria2.call("aria2.tellStatus", it["gid"], ["status"])
                        if st.get("status") == "removed":
                            break
                        await asyncio.sleep(0.1)
                except RpcError:
                    pass
                await self.forget_gid(it)
            if delete_files:
                self.delete_files(it)
                kept = unrecorded(it)
                if kept:
                    asyncio.create_task(self.notify(
                        "Kept " + os.path.basename(kept),
                        "This download finished before Downloads kept a record of its files, "
                        "so it can't tell this file is the one it wrote. Delete it yourself if it is."))
            self.items.pop(it["id"], None)

    async def do_move(self, it, where):
        waiting = sorted((i for i in self.items.values()
                          if i["kind"] == it["kind"] and i["status"] in ("queued", "paused", "later")),
                         key=lambda i: i["seq"])
        if it not in waiting:
            raise ValueError("only waiting downloads can move")
        index = waiting.index(it)
        target = {"top": 0, "up": max(0, index - 1), "down": min(len(waiting) - 1, index + 1),
                  "bottom": len(waiting) - 1}.get(where)
        if target is None:
            raise ValueError("where: top, up, down or bottom")
        seqs = sorted(i["seq"] for i in waiting)
        waiting.insert(target, waiting.pop(index))
        for i, seq in zip(waiting, seqs):
            i["seq"] = seq
        if it["kind"] != "video" and it["gid"]:
            in_aria = [i["gid"] for i in waiting if i["gid"] and i["status"] in ("queued", "paused")]
            if it["gid"] in in_aria:
                try:
                    await self.aria2.call("aria2.changePosition", it["gid"], in_aria.index(it["gid"]), "POS_SET")
                except RpcError:
                    pass

    async def do_set(self, it, req):
        opts = it.setdefault("opts", {})
        options = {}
        if "speedLimit" in req:
            opts["speedLimit"] = max(0, as_int(req["speedLimit"], 0))
            options["max-download-limit"] = str(opts["speedLimit"])
        if "connections" in req:
            opts["connections"] = max(1, min(16, as_int(req["connections"], 16)))
            options["split"] = str(opts["connections"])
            options["max-connection-per-server"] = str(opts["connections"])
        if it["kind"] != "video" and it["gid"] and options:
            try:
                await self.aria2.call("aria2.changeOption", it["gid"], options)
            except RpcError as e:
                raise ValueError(str(e))
        if req.get("url"):
            url = check_url(req["url"])
            it["url"] = url
            if it["kind"] != "video" and it["gid"]:
                try:
                    old = [u["uri"] for u in await self.aria2.call("aria2.getUris", it["gid"])]
                    await self.aria2.call("aria2.changeUri", it["gid"], 1, old, [url])
                except RpcError:
                    pass
        if "name" in req and it["status"] in ("later", "queued", "paused") and not it.get("path"):
            name = safe_name(req["name"])
            if name:
                it["name"], it["named"] = name, True
        if req.get("category") in CATEGORIES:
            it["category"] = req["category"]

    async def apply_settings(self, patch):
        old = self.settings
        self.settings = clean_settings(patch, base=old)
        self.save_settings()
        s = self.settings
        if self.aria2.alive():
            options = {
                "max-concurrent-downloads": str(s["maxActive"]),
                "max-overall-download-limit": str(s["speedLimit"]),
                "max-overall-upload-limit": str(s["uploadLimit"]),
            }
            if s["userAgent"] != old["userAgent"] and s["userAgent"]:
                options["user-agent"] = s["userAgent"]
            if s["proxy"] != old["proxy"]:
                options["all-proxy"] = s["proxy"]
            try:
                await self.aria2.call("aria2.changeGlobalOption", options)
            except RpcError as e:
                log.warning("aria2 settings: %s", e)
        if s["clipboard"] != old["clipboard"]:
            await self.clipboard_switch()
        if s["afterDone"] != "none":
            self.check_after_done()
        elif self.after_done_task and not self.after_done_task.done() \
                and asyncio.current_task() is not self.after_done_task:
            self.after_done_task.cancel()
        self.touch(save=False)

    async def capture(self, req):
        """A download the browser extension caught."""
        self.seen_browser()
        if not self.settings["browserCatch"]:
            return {"accepted": False, "reason": "catching is off"}
        url = check_url(req.get("url", ""))
        name = safe_name(req.get("filename", "")) or name_from_url(url)
        size = as_int(req.get("size"), -1)
        referer = clean_header_value(req.get("referrer") or req.get("referer") or "", 4096)
        cookies = clean_cookies(req.get("cookies", ""))
        ua = clean_header_value(req.get("userAgent", ""), 500)
        if not self.settings["browserAsk"]:
            made = await self.add({"url": url, "name": name, "referer": referer, "cookies": cookies,
                                   "userAgent": ua, "size": size, "start": "now", "probe": size < 0},
                                  source="browser")
            if self.settings["notify"] and made:
                asyncio.create_task(self.notify("Downloading", made[0]["name"] or host_of(url)))
            return {"accepted": True, "ids": [it["id"] for it in made]}
        if len(self.pending) >= MAX_PENDING:
            return {"accepted": False, "reason": "too many waiting, left to the browser"}
        pid = new_id()
        future = asyncio.get_running_loop().create_future()
        cat = category_of(name)
        self.pending[pid] = {
            "pid": pid, "url": url, "name": name, "size": size, "category": cat,
            "dir": self.item_dir(cat), "type": clean_header_value(str(req.get("mime", "")), 100),
            "referer": referer, "cookies": cookies, "userAgent": ua,
            "duplicate": any(i["url"] == url for i in self.items.values()),
            "host": host_of(url), "created": now(), "future": future,
        }
        self.touch(save=False)
        self.broadcast(self.snapshot())
        self.broadcast({"ev": "open", "page": "confirm", "pid": pid})
        try:
            return await asyncio.wait_for(asyncio.shield(future), CAPTURE_WAIT)
        except asyncio.TimeoutError:
            return {"accepted": False, "reason": "no answer, left to the browser"}
        finally:
            self.pending.pop(pid, None)
            self.touch(save=False)

    async def decide(self, req):
        p = self.pending.get(req.get("pid"))
        if not p or p["future"].done():
            raise ValueError("that download is gone")
        action = req.get("action")
        if action in ("start", "later"):
            dl = {"url": p["url"], "name": req.get("name") or p["name"], "referer": p["referer"],
                  "cookies": p["cookies"], "userAgent": p["userAgent"], "size": p["size"],
                  "start": "now" if action == "start" else "later", "probe": p["size"] < 0}
            if req.get("dir"):
                dl["dir"] = req["dir"]
            if req.get("category") in CATEGORIES:
                dl["category"] = req["category"]
            made = await self.add(dl, source="browser")
            result = {"accepted": True, "ids": [it["id"] for it in made]}
        elif action == "browser":
            result = {"accepted": False, "reason": "left to the browser"}
        elif action == "cancel":
            result = {"accepted": True, "ids": []}
        else:
            raise ValueError("action: start, later, browser or cancel")
        if not p["future"].done():
            p["future"].set_result(result)
        return result

    def seen_browser(self):
        if now() - self.browser_seen > 30:
            self.browser_seen = int(now())
            try:
                write_private(os.path.join(DATA_DIR, "browser.json"), json.dumps({"seen": self.browser_seen}))
            except OSError:
                pass

    async def dispatch(self, req, writer):
        cmd = req.get("cmd")
        if cmd == "ping":
            return {"version": VERSION}
        if cmd == "subscribe":
            self.subs.add(writer)
            writer.write((json.dumps(self.snapshot(), ensure_ascii=False) + "\n").encode())
            return {}
        if cmd == "status":
            return self.snapshot()
        if cmd == "add":
            source = req.get("source") if req.get("source") in ("panel", "cli", "clipboard", "browser") else "cli"
            made = await self.add(req, source=source)
            dup = [it["id"] for it in made if sum(1 for i in self.items.values() if i["url"] == it["url"]) > 1]
            return {"ids": [it["id"] for it in made], "duplicates": dup}
        if cmd == "probe":
            url = check_url(req.get("url", ""))
            result = {"category": "other", "video": is_video_site(url), "torrent": is_torrent(url)}
            if url.startswith("http") and not result["torrent"] and not result["video"]:
                info = await self.probe(url, clean_header_value(req.get("referer", ""), 4096),
                                        clean_cookies(req.get("cookies", "")))
                result.update(info)
                result["category"] = category_of(info.get("name", ""))
            else:
                result.update(ok=True, name=name_from_url(url), size=-1, page=result["video"])
            result["dir"] = self.item_dir(result["category"])
            result["duplicate"] = any(i["url"] == url for i in self.items.values())
            return result
        if cmd == "formats":
            return await self.formats(req.get("url", ""))
        if cmd == "pause":
            await self.do_pause(self.pick(req))
        elif cmd == "resume":
            await self.do_resume(self.pick(req))
        elif cmd == "retry":
            await self.do_resume([it for it in self.pick(req) if it["status"] in ("error", "stopped", "paused")])
        elif cmd == "redownload":
            for it in self.pick(req):
                if it["status"] in FINAL:
                    it.update(status="stopped", path="", done=0, finished=0, error="", files=[], partMade=False)
                    it.pop("engine", None)
                    await self.do_resume([it])
        elif cmd == "remove":
            await self.do_remove(self.pick(req), bool(req.get("deleteFiles")))
        elif cmd == "clear":
            states = {"done": ("done",), "failed": ("error", "stopped"),
                      "finished": FINAL}.get(req.get("which", "done"), ("done",))
            for it in [i for i in self.items.values() if i["status"] in states]:
                self.items.pop(it["id"], None)
        elif cmd == "move":
            await self.do_move(self.pick(req)[0], req.get("to", ""))
        elif cmd == "set":
            await self.do_set(self.pick(req)[0], req)
        elif cmd == "open":
            self.open_path(self.pick(req)[0])
            return {}
        elif cmd == "reveal":
            self.reveal(self.pick(req)[0])
            return {}
        elif cmd == "copy":
            it = self.pick(req)[0]
            self.clip_own = it["url"]
            await self.copy_text(it["url"])
            return {}
        elif cmd == "settings":
            await self.apply_settings(req.get("patch") or {})
            return {"settings": self.settings}
        elif cmd == "startQueue":
            await self.do_resume([i for i in self.items.values() if i["status"] == "later"])
        elif cmd == "watch":
            self.watching = req.get("id") if req.get("id") in self.items else None
            self.wake.set()
            return {}
        elif cmd == "capture":
            return await self.capture(req)
        elif cmd == "decide":
            return await self.decide(req)
        elif cmd == "browser-config":
            self.seen_browser()
            self.touch(save=False)
            s = self.settings
            return {"catch": s["browserCatch"], "types": s["catchTypes"],
                    "minBytes": s["browserMinKB"] * 1024, "videoButton": s["videoButton"],
                    "version": VERSION}
        elif cmd == "page":
            # The extension's video button or "download with" menu: open the add card.
            url = check_url(req.get("url", ""))
            self.seen_browser()
            self.broadcast({"ev": "open", "page": "add", "url": url, "video": bool(req.get("video")),
                            "referer": clean_header_value(req.get("referer", ""), 4096)})
            return {"shown": bool(self.subs)}
        elif cmd == "shutdown":
            asyncio.get_running_loop().call_soon(self.request_stop)
            return {}
        else:
            raise ValueError("unknown command %r" % cmd)
        self.touch()
        return {}

    async def client(self, reader, writer):
        sock = writer.get_extra_info("socket")
        try:
            creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            if struct.unpack("3i", creds)[1] != os.getuid():
                writer.close()
                return
        except OSError:
            writer.close()
            return
        tasks = set()

        async def answer(req):
            rid = req.get("id")
            try:
                reply = {"id": rid, "ok": True}
                reply.update(await self.dispatch(req, writer) or {})
            except (ValueError, KeyError, TypeError, OSError, RpcError) as e:
                reply = {"id": rid, "ok": False, "error": str(e)[:500]}
            except Exception as e:  # keep the daemon up whatever one request does
                log.exception("command %s failed", req.get("cmd"))
                reply = {"id": rid, "ok": False, "error": "internal error: %s" % type(e).__name__}
            try:
                writer.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
                await writer.drain()
            except (ConnectionError, RuntimeError):
                pass

        try:
            while True:
                try:
                    line = await reader.readline()
                except (asyncio.LimitOverrunError, ValueError):
                    break
                if not line:
                    break
                try:
                    req = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(req, dict):
                    continue
                task = asyncio.create_task(answer(req))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except ConnectionError:
            pass
        finally:
            self.subs.discard(writer)
            try:
                writer.close()
            except Exception:
                pass

    # -- clipboard ------------------------------------------------------------

    async def clipboard_switch(self):
        if self.clip_proc and self.clip_proc.returncode is None:
            self.clip_proc.terminate()
        self.clip_proc = None
        if self.settings["clipboard"] and shutil.which("wl-paste") and os.environ.get("WAYLAND_DISPLAY"):
            asyncio.create_task(self.clipboard_watch())

    async def clipboard_watch(self):
        try:
            proc = await asyncio.create_subprocess_exec(
                "wl-paste", "--watch", "echo", "x", stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            return
        self.clip_proc = proc
        first = True
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            if first:
                # wl-paste reports what is already on the clipboard when it starts.
                first = False
                await self.clipboard_changed(remember_only=True)
                continue
            try:
                await self.clipboard_changed()
            except Exception:
                log.exception("clipboard check failed")
        if self.clip_proc is proc and self.settings["clipboard"] and not self.stopping:
            await asyncio.sleep(5)
            if self.clip_proc is proc:
                asyncio.create_task(self.clipboard_watch())

    async def read_clip(self, *args, cap=8192):
        try:
            proc = await asyncio.create_subprocess_exec(
                "wl-paste", *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            return b""
        try:
            data = await asyncio.wait_for(proc.stdout.read(cap + 1), 3)
        except asyncio.TimeoutError:
            data = b""
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        return data if len(data) <= cap else b""

    async def clipboard_changed(self, remember_only=False):
        types = (await self.read_clip("--list-types")).decode("utf-8", "replace").split()
        # Password managers mark secrets; never even read those.
        if any("passwordmanagerhint" in t.lower() for t in types):
            return
        if not any(t.startswith("text/plain") or t in ("TEXT", "STRING", "UTF8_STRING") for t in types):
            return
        text = (await self.read_clip("--no-newline", "--type", "text")).decode("utf-8", "replace").strip()
        if not text or len(text) > 4096 or any(c.isspace() for c in text) or text == self.clip_last:
            return
        self.clip_last = text
        if remember_only or text == self.clip_own:
            return
        try:
            url = check_url(text)
        except ValueError:
            return
        name = name_from_url(url)
        if not (url.startswith("magnet:") or ext_of(name) in set(self.settings["catchTypes"].split())):
            return
        if any(i["url"] == url for i in self.items.values()) or now() - self.clip_at < 3:
            return
        self.clip_at = now()
        action = await self.notify("Download this link?",
                                   "%s\n%s" % (name, host_of(url)) if name else host_of(url),
                                   [("download", "Download"), ("options", "Options…")])
        if action == "download":
            await self.add({"url": url, "start": "now"}, source="clipboard")
        elif action == "options":
            self.broadcast({"ev": "open", "page": "add", "url": url, "video": False, "referer": ""})

    async def copy_text(self, text):
        if not shutil.which("wl-copy"):
            return
        proc = await asyncio.create_subprocess_exec(
            "wl-copy", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        await proc.communicate(text.encode())

    # -- schedule and after-done ---------------------------------------------

    async def scheduler(self):
        last = time.localtime()
        while not self.stopping:
            await asyncio.sleep(20)
            cur = time.localtime()
            try:
                await self.schedule_tick(last, cur)
            except Exception:
                log.exception("schedule check failed")
            last = cur

    async def schedule_tick(self, last, cur):
        sched = self.settings["schedule"]
        if not sched["enabled"]:
            return

        def crossed(hhmm):
            if not hhmm:
                return False
            h, m = map(int, hhmm.split(":"))
            target = h * 60 + m
            a = last.tm_hour * 60 + last.tm_min
            b = cur.tm_hour * 60 + cur.tm_min
            if b < a:   # midnight passed
                return target > a or target <= b
            return a < target <= b

        if cur.tm_wday in sched["days"] and crossed(sched["start"]):
            later = [i for i in self.items.values() if i["status"] == "later"]
            if later:
                log.info("schedule: starting %d", len(later))
                await self.do_resume(later, from_schedule=True)
                self.touch()
                if self.settings["notify"]:
                    asyncio.create_task(self.notify(
                        "Scheduled downloads started", "%d download%s" % (len(later), "" if len(later) == 1 else "s")))
        if crossed(sched["stop"]):
            running = [i for i in self.items.values() if i.get("sched") and i["status"] in ("active", "queued")]
            if running:
                log.info("schedule: stopping %d", len(running))
                for it in running:
                    if runs_here(it):
                        self.stop_video(it, "later")
                    elif it["gid"]:
                        try:
                            await self.aria2.call("aria2.forcePause", it["gid"])
                        except RpcError:
                            pass
                        it["status"] = "paused"
                        await self.forget_gid(it)
                        it["status"] = "later"
                self.touch()

    def check_after_done(self):
        if self.settings["afterDone"] == "none":
            return
        busy = any(i["status"] in ("active", "queued") for i in self.items.values())
        if busy or (self.after_done_task and not self.after_done_task.done()):
            return
        if not any(i["status"] in ("done", "seeding") and now() - i.get("finished", 0) < 600
                   for i in self.items.values()):
            return
        self.after_done_task = asyncio.create_task(self.after_done())

    async def after_done(self):
        action = self.settings["afterDone"]
        verb = {"suspend": "Suspending", "poweroff": "Shutting down"}[action]
        notice = asyncio.create_task(self.notify("Downloads finished", "%s in 60 seconds" % verb,
                                                 [("cancel", "Cancel")], icon="system-shutdown"))
        loop = asyncio.get_running_loop()
        until = loop.time() + 60
        done, _ = await asyncio.wait({notice}, timeout=60)
        cancelled = (notice in done and notice.result() == "cancel") or self.settings["afterDone"] != action
        # No notification daemon, or one closed early: still wait out the
        # minute, during which "When done" can be set back to nothing.
        while not cancelled and loop.time() < until:
            await asyncio.sleep(min(1, until - loop.time()))
            cancelled = self.settings["afterDone"] != action
        await self.apply_settings({"afterDone": "none"})
        if cancelled or any(i["status"] in ("active", "queued") for i in self.items.values()):
            log.info("after-done %s called off", action)
            return
        log.info("after-done: %s", action)
        try:
            self.save_items()
        except OSError:
            pass
        spawn(["systemctl", action])

    # -- main loop ------------------------------------------------------------

    def request_stop(self):
        self.stopping = True
        self.wake.set()

    async def restore(self):
        live = sorted((it for it in self.items.values() if it["status"] in ("active", "queued", "paused")),
                      key=lambda i: i["seq"])
        for it in live:
            if runs_here(it):
                it["status"] = "queued" if it["status"] in ("active", "queued") else "paused"
                continue
            await self.launch(it, paused=it["status"] == "paused", resume=bool(it.get("path")))

    async def ticker(self):
        last_save = now()
        while not self.stopping:
            if not self.aria2.alive():
                log.warning("aria2 stopped; starting it again")
                try:
                    await self.aria2.start(self.settings)
                    await self.restore()
                except Exception as e:
                    log.error("aria2 won't start: %s", e)
                    await asyncio.sleep(10)
            await self.poll()
            await self.start_videos()
            if self.watching:
                await self.send_detail()
            busy = any(i["status"] in ("active", "queued", "seeding") for i in self.items.values())
            if self.snapshot_due:
                self.snapshot_due = False
                self.broadcast(self.snapshot())
            elif busy:
                self.broadcast(self.progress())
            if self.save_due or (busy and now() - last_save > 15):
                try:
                    self.save_items()
                    last_save = now()
                except OSError as e:
                    log.error("can't save the list: %s", e)
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), 1 if busy or self.watching else 30)
            except asyncio.TimeoutError:
                pass
            await asyncio.sleep(0.05)

    async def send_detail(self):
        it = self.items.get(self.watching)
        if not it:
            self.watching = None
            return
        detail = {"ev": "detail", "id": it["id"], "cells": [], "uris": [], "files": 0, "peers": 0}
        if it["status"] in ("done", "seeding"):
            detail["cells"] = [1.0] * 100
        elif it["kind"] != "video" and it["gid"]:
            try:
                st = await self.aria2.call("aria2.tellStatus", it["gid"],
                                           ["bitfield", "numPieces", "pieceLength", "files"])
                uris = await self.aria2.call("aria2.getUris", it["gid"])
            except RpcError:
                st, uris = {}, []
            pieces = as_int(st.get("numPieces"), 0)
            bits = st.get("bitfield", "")
            if pieces and bits:
                values = []
                for ch in bits:
                    v = int(ch, 16)
                    values.extend((v >> s) & 1 for s in (3, 2, 1, 0))
                values = values[:pieces]
                cells = min(100, pieces)
                out = []
                for c in range(cells):
                    a, b = c * pieces // cells, (c + 1) * pieces // cells
                    out.append(round(sum(values[a:b]) / max(1, b - a), 2))
                detail["cells"] = out
            detail["files"] = len(st.get("files") or [])
            detail["pieceLength"] = as_int(st.get("pieceLength"), 0)
            hosts = {}
            for u in uris or []:
                h = host_of(u.get("uri", ""))
                if h and h not in hosts:
                    hosts[h] = u.get("status", "")
            detail["uris"] = [{"host": h, "status": s} for h, s in list(hosts.items())[:8]]
            if it["kind"] == "torrent":
                try:
                    detail["peers"] = len(await self.aria2.call("aria2.getPeers", it["gid"]))
                except RpcError:
                    pass
        elif it.get("total", 0) > 0:
            frac = it.get("done", 0) / it["total"]
            detail["cells"] = [1.0 if (c + 1) / 100 <= frac else 0.0 for c in range(100)]
        self.broadcast(detail)

    async def run(self):
        # yt-dlp is "#!/usr/bin/env python3": with a mise or pyenv shim first on
        # PATH it would start on a Python that doesn't have it.
        os.environ["PATH"] = "/usr/local/bin:/usr/bin:" + os.environ.get("PATH", "")
        for d in (CONFIG_DIR, DATA_DIR, STATE_DIR, RUNTIME_DIR):
            private_dir(d)
        lock = open(os.path.join(RUNTIME_DIR, "daemon.lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("dlm is already running", file=sys.stderr)
            return 0
        if not self.aria2.binary:
            print("aria2c is missing: omarchy pkg add aria2", file=sys.stderr)
            return 1
        self.load_items()
        await self.aria2.start(self.settings)
        await self.restore()
        if self.ytdlp:
            try:
                p = await asyncio.create_subprocess_exec(self.ytdlp, "--version", stdout=asyncio.subprocess.PIPE,
                                                         stderr=asyncio.subprocess.DEVNULL)
                self.ytdlp_version = (await asyncio.wait_for(p.communicate(), 20))[0].decode().strip()[:40]
            except Exception:
                pass
        try:
            os.unlink(SOCKET_PATH)
        except FileNotFoundError:
            pass
        old_umask = os.umask(0o177)
        try:
            server = await asyncio.start_unix_server(self.client, path=SOCKET_PATH, limit=MAX_LINE)
        finally:
            os.umask(old_umask)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            loop.add_signal_handler(sig, self.request_stop)
        await self.clipboard_switch()
        sched = asyncio.create_task(self.scheduler())
        log.info("dlm %s ready, %d downloads in the list", VERSION, len(self.items))
        try:
            await self.ticker()
        finally:
            sched.cancel()
            server.close()
            self.broadcast({"ev": "bye"})
            for it in list(self.items.values()):
                if runs_here(it) and it["id"] in self.videos:
                    self.stop_video(it, "queued")
            for proc in [p for p in self.videos.values() if p is not None]:
                try:
                    await asyncio.wait_for(proc.wait(), 8)
                except asyncio.TimeoutError:
                    pass
            for it in self.items.values():
                if runs_here(it) and it["status"] == "active":
                    it["status"] = "queued"
            if self.clip_proc and self.clip_proc.returncode is None:
                self.clip_proc.terminate()
            await self.poll()
            try:
                self.save_items()
            except OSError:
                pass
            await self.aria2.stop()
            try:
                os.unlink(SOCKET_PATH)
            except OSError:
                pass
            log.info("stopped")
        return 0


def spawn(argv):
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        log.warning("can't run %s: %s", argv[0], e)


# ---------------------------------------------------------------------------
# Clients: CLI and the browser's native-messaging host

def setup_logging(to_file):
    if to_file:
        private_dir(STATE_DIR)
        handler = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1 << 20, backupCount=2)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        os.chmod(LOG_FILE, 0o600)
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(logging.Formatter("dlm: %(message)s"))
    log.addHandler(stream)
    log.setLevel(logging.INFO)


UNIT_PATH = os.path.join(CONFIG_HOME, "systemd", "user", "dlm.service")


def start_daemon():
    """Start the user service, or a plain background daemon without it."""
    if os.path.exists(UNIT_PATH) and shutil.which("systemctl"):
        if subprocess.run(["systemctl", "--user", "start", "dlm.service"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return
    subprocess.Popen(["/usr/bin/python3", "-B", os.path.realpath(__file__), "serve"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def connect(autostart=True, wait=10.0):
    deadline = time.time() + wait
    started = False
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(SOCKET_PATH)
            return s
        except OSError as e:
            s.close()
            if e.errno not in (errno.ENOENT, errno.ECONNREFUSED) or not autostart or time.time() > deadline:
                raise ConnectionError("the download daemon isn't running")
            if not started:
                start_daemon()
                started = True
            time.sleep(0.15)


def request(payload, timeout=30, autostart=True):
    s = connect(autostart)
    s.settimeout(timeout)
    with s:
        s.sendall((json.dumps(dict(payload, id=1)) + "\n").encode())
        buf = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                raise ConnectionError("the daemon closed the connection")
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                msg = json.loads(line)
                if msg.get("id") == 1:
                    return msg
            if len(buf) > (64 << 20):
                raise ConnectionError("answer too big")


# What the browser may ask for, and the only fields it may send with each.
# Folders, names, headers and passwords stay with the panel and the CLI.
BROWSER_COMMANDS = {
    "ping": (),
    "browser-config": (),
    "capture": ("url", "filename", "referrer", "cookies", "userAgent", "size", "mime"),
    "page": ("url", "video", "referer"),
    "add": ("urls", "referer", "cookies", "userAgent", "start"),
}


def native_host():
    """Chrome native messaging: 4-byte length + JSON, one message per call."""
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        head = stdin.read(4)
        if len(head) < 4:
            return 0
        size = struct.unpack("<I", head)[0]
        if size > MAX_LINE:
            return 1
        try:
            msg = json.loads(stdin.read(size))
        except ValueError:
            msg = {}
        cmd = msg.get("cmd") if isinstance(msg, dict) else None
        if cmd not in BROWSER_COMMANDS:
            reply = {"ok": False, "error": "not allowed"}
        else:
            clean = {k: msg[k] for k in BROWSER_COMMANDS[cmd] if k in msg}
            clean["cmd"] = cmd
            if cmd == "add":
                clean["source"] = "browser"
                if not isinstance(clean.get("urls"), list) or len(clean["urls"]) > 500:
                    clean["urls"] = []
            try:
                reply = request(clean, timeout=CAPTURE_WAIT + 30)
            except (ConnectionError, OSError, ValueError) as e:
                reply = {"ok": False, "error": str(e)}
        reply.pop("id", None)
        data = json.dumps(reply).encode()
        stdout.write(struct.pack("<I", len(data)) + data)
        stdout.flush()


# Two folders down: the marketplace takes a manifest.json in the top folder
# or one below it for a plugin of its own.
EXTENSION_DIR = os.path.join(PLUGIN_DIR, "browser", "extension")
EXTENSION_MANIFEST = os.path.join(EXTENSION_DIR, "manifest.json")
HOST_NAME = "io.github.yassinesawahi.downloads"
BROWSER_HOST_DIRS = {
    "Google Chrome": "~/.config/google-chrome/NativeMessagingHosts",
    "Chrome Beta": "~/.config/google-chrome-beta/NativeMessagingHosts",
    "Chromium": "~/.config/chromium/NativeMessagingHosts",
    "Brave": "~/.config/BraveSoftware/Brave-Browser/NativeMessagingHosts",
    "Edge": "~/.config/microsoft-edge/NativeMessagingHosts",
    "Vivaldi": "~/.config/vivaldi/NativeMessagingHosts",
}


def extension_id():
    key = read_json(EXTENSION_MANIFEST, {}).get("key", "")
    if not key:
        return ""
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def bridge_installed():
    return any(os.path.exists(os.path.join(os.path.expanduser(d), HOST_NAME + ".json"))
               for d in BROWSER_HOST_DIRS.values())


def write_if_changed(path, text):
    if read_text(path) == text:
        return False
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def unit_quote(path):
    """A path for ExecStart=, quoted when it has spaces; % and $ doubled."""
    path = path.replace("%", "%%").replace("$", "$$")
    return '"%s"' % path.replace("\\", "\\\\").replace('"', '\\"') if re.search(r'[\s"\\]', path) else path


def desktop_quote(path):
    """A path for a desktop entry's Exec=, quoted per the spec, % doubled."""
    if re.search(r'[\s"`$\\\'><~|&;*?#()]', path):
        path = '"%s"' % re.sub(r'(["`$\\])', r"\\\1", path)
    return path.replace("\\", "\\\\").replace("%", "%%")


def install(quiet=False):
    done = []
    bin_dir = os.path.join(HOME, ".local", "bin")
    os.makedirs(bin_dir, exist_ok=True)
    link = os.path.join(bin_dir, "dlm")
    if not os.path.lexists(link):
        os.symlink(WRAPPER, link)
        done.append("the dlm command, in ~/.local/bin")
    os.makedirs(os.path.dirname(UNIT_PATH), exist_ok=True)
    unit = (
        "[Unit]\nDescription=Downloads (aria2 + yt-dlp) for the Omarchy bar\n"
        "After=graphical-session.target\n\n"
        "[Service]\nType=simple\nExecStart=%s serve\nRestart=on-failure\nRestartSec=3\n"
        # Downloads get the usual 0644; the daemon's own files and folders
        # are made private explicitly.
        "UMask=0022\nTimeoutStopSec=20\n") % unit_quote(WRAPPER)
    if write_if_changed(UNIT_PATH, unit):
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        done.append("the dlm.service user unit")
    ext_id = extension_id()
    if ext_id:
        host = json.dumps({"name": HOST_NAME, "description": "Downloads for Omarchy",
                           "path": WRAPPER + "-native-host", "type": "stdio",
                           "allowed_origins": ["chrome-extension://%s/" % ext_id]}, indent=2)
        for browser, folder in BROWSER_HOST_DIRS.items():
            folder = os.path.expanduser(folder)
            if not os.path.isdir(os.path.dirname(folder)):
                continue
            os.makedirs(folder, exist_ok=True)
            if write_if_changed(os.path.join(folder, HOST_NAME + ".json"), host):
                done.append("the browser bridge for %s" % browser)
    apps = os.path.join(_xdg("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), "applications")
    os.makedirs(apps, exist_ok=True)
    desktop = (
        "[Desktop Entry]\nType=Application\nName=Downloads\n"
        "Comment=Download with the Omarchy download manager\n"
        "Exec=%s add %%u\nIcon=folder-download\nTerminal=false\nNoDisplay=true\n"
        "MimeType=x-scheme-handler/magnet;application/x-bittorrent;\n") % desktop_quote(WRAPPER)
    if write_if_changed(os.path.join(apps, "dlm.desktop"), desktop):
        subprocess.run(["update-desktop-database", apps], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        done.append("a handler for magnet links and .torrent files")
        for mime in ("x-scheme-handler/magnet", "application/x-bittorrent"):
            current = subprocess.run(["xdg-mime", "query", "default", mime], capture_output=True,
                                     text=True).stdout.strip()
            if not current:
                subprocess.run(["xdg-mime", "default", "dlm.desktop", mime], check=False)
    if not quiet:
        for line in done or ["everything was already in place"]:
            print("  •", line)
        if ext_id:
            print("\nBrowser extension id: %s" % ext_id)
            print("Load it once: open chrome://extensions, switch on Developer mode,")
            print("press “Load unpacked” and pick %s" % EXTENSION_DIR)
    return 0


def fmt_row(it):
    pct = "%3d%%" % (100 * it.get("done", 0) // it["total"]) if it.get("total", 0) > 0 else ""
    speed = human_size(it.get("speed", 0)) + "/s" if it.get("speed") else ""
    return "%s  %-8s %4s  %-10s %s" % (it["id"], it["status"], pct, speed, it.get("name") or it["url"])


def cli(argv):
    import argparse
    p = argparse.ArgumentParser(prog="dlm", description="Download manager (aria2 + yt-dlp) for the Omarchy bar")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="download links (magnet, .torrent, batch like file[01-20].jpg)")
    a.add_argument("urls", nargs="+")
    a.add_argument("-d", "--dir")
    a.add_argument("-o", "--name")
    a.add_argument("-c", "--connections", type=int)
    a.add_argument("--limit", help="speed limit like 2M")
    a.add_argument("--later", action="store_true", help="put it in the scheduled queue")
    a.add_argument("--paused", action="store_true")
    a.add_argument("--video", action="store_true", help="grab the video on a web page with yt-dlp")
    a.add_argument("--quality", choices=VIDEO_QUALITIES)
    a.add_argument("--playlist", action="store_true")
    a.add_argument("--checksum", help="sha-256=<hex>")
    a.add_argument("--referer")
    sub.add_parser("ls", help="list downloads")
    for name in ("pause", "resume", "retry", "rm"):
        s = sub.add_parser(name, help="%s downloads by id, or 'all'" % name)
        s.add_argument("ids", nargs="+")
        if name == "rm":
            s.add_argument("--files", action="store_true", help="also delete the files")
    l = sub.add_parser("limit", help="speed limit for everything, like 2M; 0 for none")
    l.add_argument("rate")
    sub.add_parser("status", help="everything as JSON")
    sub.add_parser("serve", help="run the daemon")
    sub.add_parser("start", help="start the daemon in the background if it isn't running")
    sub.add_parser("stop", help="stop the daemon")
    sub.add_parser("install", help="CLI link, user unit, browser bridge, magnet handler")
    sub.add_parser("native-host", help="the browser extension's bridge (the browser starts it)")
    sub.add_parser("version")
    args = p.parse_args(argv)

    if args.cmd == "serve":
        setup_logging(True)
        return asyncio.run(Daemon().run())
    if args.cmd == "native-host":
        return native_host()
    if args.cmd == "install":
        return install()
    if args.cmd == "version":
        print(VERSION)
        return 0
    if args.cmd == "start":
        try:
            connect(autostart=True, wait=15).close()
            return 0
        except (ConnectionError, OSError) as e:
            print("dlm:", e, file=sys.stderr)
            return 1
    try:
        if args.cmd == "add":
            req = {"cmd": "add", "urls": args.urls, "source": "cli",
                   "start": "later" if args.later else "paused" if args.paused else "now",
                   "video": args.video, "playlist": args.playlist}
            for key, value in (("dir", args.dir), ("name", args.name), ("connections", args.connections),
                               ("format", args.quality), ("checksum", args.checksum), ("referer", args.referer)):
                if value:
                    req[key] = os.path.abspath(os.path.expanduser(value)) if key == "dir" else value
            if args.limit:
                req["speedLimit"] = parse_rate(args.limit)
            reply = request(req, timeout=120)
            if reply.get("ok"):
                print("added", " ".join(reply["ids"]))
        elif args.cmd == "ls":
            reply = request({"cmd": "status"})
            for it in reply.get("items", []):
                print(fmt_row(it))
        elif args.cmd in ("pause", "resume", "retry", "rm"):
            req = {"cmd": "remove" if args.cmd == "rm" else args.cmd,
                   "ids": "all" if args.ids == ["all"] else args.ids}
            if args.cmd == "rm":
                req["deleteFiles"] = args.files
            reply = request(req)
        elif args.cmd == "limit":
            reply = request({"cmd": "settings", "patch": {"speedLimit": parse_rate(args.rate)}})
        elif args.cmd == "status":
            reply = request({"cmd": "status"})
            print(json.dumps(reply, indent=2))
        elif args.cmd == "stop":
            reply = request({"cmd": "shutdown"}, autostart=False)
        else:
            return 2
    except (ConnectionError, OSError, ValueError) as e:
        print("dlm:", e, file=sys.stderr)
        return 1
    if not reply.get("ok"):
        print("dlm:", reply.get("error", "failed"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    # Chrome starts the native host with the extension's origin as its argument.
    if len(sys.argv) > 1 and sys.argv[1].startswith("chrome-extension://"):
        sys.exit(native_host())
    if len(sys.argv) == 3 and sys.argv[1] == "_fetch":
        sys.exit(fetch_main(sys.argv[2]))
    sys.exit(cli(sys.argv[1:]))
