#!/usr/bin/python3 -B
"""Tests for dlm: helpers, and the real daemon against a local web server.

    /usr/bin/python3 -B tests/test_dlm.py           # everything
    /usr/bin/python3 -B tests/test_dlm.py Helpers   # one group

The daemon runs with its own config, data, state and runtime folders in a
temporary directory, so the real list and settings are never touched.
"""

import base64
import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import zlib

sys.dont_write_bytecode = True
ROOT = tempfile.mkdtemp(prefix="dlm-test-")
for var, sub in (("XDG_RUNTIME_DIR", "run"), ("XDG_CONFIG_HOME", "config"),
                 ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state")):
    os.makedirs(os.path.join(ROOT, sub), mode=0o700)
    os.environ[var] = os.path.join(ROOT, sub)
os.environ.pop("WAYLAND_DISPLAY", None)
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent"

BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend")
sys.path.insert(0, BACKEND)
import dlm  # noqa: E402

DL = os.path.join(ROOT, "downloads")
BIG = os.urandom(6 * 1024 * 1024 + 12345)
SMALL = b"%PDF-1.4 tiny\n" * 100
LOGIN = "Basic " + base64.b64encode(b"u:pw").decode()


def bencode(x):
    if isinstance(x, int):
        return b"i%de" % x
    if isinstance(x, str):
        x = x.encode()
    if isinstance(x, bytes):
        return b"%d:%s" % (len(x), x)
    return b"d" + b"".join(bencode(k) + bencode(v) for k, v in sorted(x.items())) + b"e"


TORRENT = bencode({"info": {"length": 10, "name": "t.bin", "piece length": 16384,
                            "pieces": hashlib.sha1(b"0123456789").digest()}})


class Server(http.server.BaseHTTPRequestHandler):
    """Serves files with Range support; slow when the test asks for it."""
    protocol_version = "HTTP/1.1"
    slow = False
    ranges = []
    hits = {}
    cookies = []          # (Host header, Cookie header) for every request
    log = []              # (path, Host, Cookie, Authorization) for every request


    def log_message(self, *args):
        pass

    def route(self):
        path = self.path.split("?")[0]
        Server.hits[path] = Server.hits.get(path, 0) + 1
        Server.cookies.append((self.headers.get("Host", ""), self.headers.get("Cookie", "")))
        Server.log.append((path, self.headers.get("Host", ""), self.headers.get("Cookie", ""),
                           self.headers.get("Authorization", "")))
        path = re.sub(r"^/(p|flip)/", "/", path)
        if path == "/t.torrent":
            return TORRENT, "application/x-bittorrent", {}, False
        if path in ("/file.bin", "/again.bin", "/slow.bin") or path.startswith("/b"):
            return BIG, "application/octet-stream", {}, True
        if path == "/cd":
            return SMALL, "application/pdf", {
                "Content-Disposition": "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf"}, True
        if path == "/evil":
            return SMALL, "application/octet-stream", {
                "Content-Disposition": 'attachment; filename="../../.bashrc"'}, True
        if path == "/noresume.bin":
            return SMALL, "application/octet-stream", {}, False
        if path == "/clip.mp4":
            return BIG[:300000], "video/mp4", {}, True
        if path == "/page.html":
            return b"<html><body>hi</body></html>", "text/html; charset=utf-8", {}, False
        return None, None, None, None

    def send_body(self, head_only):
        path = self.path.split("?")[0]
        if path.startswith(("/p/", "/flip/")):
            # Only with the cookie or the login. /flip/ shows a HEAD the file,
            # but sends a GET on to another host: what a probe sees isn't what
            # the download gets.
            if "sid=s3cret" not in (self.headers.get("Cookie") or "") \
                    and self.headers.get("Authorization") != LOGIN:
                Server.route(self)
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.startswith("/flip/") and not head_only:
                Server.route(self)
                self.send_response(302)
                self.send_header("Location", "http://localhost:%d/%s" % (self.server.server_address[1], path[6:]))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        if path.startswith("/hop/"):
            # Send the client on to another host name for the same server.
            Server.route(self)
            port = self.server.server_address[1]
            self.send_response(302)
            self.send_header("Location", "http://localhost:%d/%s" % (port, path[5:]))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path.startswith("/huge"):
            # Far bigger than the drive (4 TB; aria2 keeps a bit per megabyte,
            # so a petabyte would cost it gigabytes of memory): a little is sent, slowly.
            size = 1 << 42
            start, end, status = 0, size - 1, 200
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                start = int(a or 0)
                end = min(int(b), size - 1) if b else size - 1
                status = 206
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if not head_only:
                try:
                    for _ in range(40):
                        self.wfile.write(b"\0" * 32768)
                        time.sleep(0.05)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True
            return
        body, ctype, extra, ranged = self.route()
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start, end, status = 0, len(body) - 1, 200
        rng = self.headers.get("Range")
        if ranged and rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else 0
            end = min(int(b), len(body) - 1) if b else len(body) - 1
            status = 206
            Server.ranges.append((self.path, start))
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(end - start + 1))
        if ranged:
            self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, len(body)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if head_only:
            return
        pos = start
        try:
            while pos <= end:
                chunk = body[pos:min(end + 1, pos + 32768)]
                self.wfile.write(chunk)
                pos += len(chunk)
                if Server.slow or self.path.startswith("/slow"):
                    time.sleep(0.05)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_HEAD(self):
        self.send_body(True)

    def do_GET(self):
        self.send_body(False)


def start_server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d" % httpd.server_address[1]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with open(path, "rb") as f:
        return sha(f.read())


class Helpers(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(dlm.safe_name("../../etc/passwd"), "passwd")
        self.assertEqual(dlm.safe_name("..\\..\\x.exe"), "x.exe")
        self.assertEqual(dlm.safe_name(".bashrc"), "bashrc")
        self.assertEqual(dlm.safe_name("a\x00b\nc.zip"), "abc.zip")
        self.assertEqual(dlm.safe_name(".."), "")
        long = dlm.safe_name("é" * 300 + ".tar.gz")
        self.assertTrue(long.endswith(".gz") and len(long.encode()) <= 240)

    def test_names_hide_no_direction_tricks(self):
        # "invoice<RLO>fdp.exe" would read as "invoiceexe.pdf".
        self.assertEqual(dlm.safe_name("invoice\u202efdp.exe"), "invoicefdp.exe")
        self.assertEqual(dlm.safe_name("a\u2066b\u2069\u200f\x85c\u2028.txt"), "abc.txt")
        # A zero-width non-joiner is part of Persian words: kept.
        self.assertEqual(dlm.safe_name("\u0646\u0627\u0645\u0647\u200c\u0647\u0627.pdf"),
                         "\u0646\u0627\u0645\u0647\u200c\u0647\u0627.pdf")

    def test_paths_stay_in_their_folder(self):
        folder = os.path.join(ROOT, "inside")
        os.makedirs(os.path.join(folder, "sub"), exist_ok=True)
        link = os.path.join(folder, "out")
        if not os.path.lexists(link):
            os.symlink(ROOT, link)
        self.assertTrue(dlm.inside(os.path.join(folder, "a.bin"), folder))
        self.assertTrue(dlm.inside(os.path.join(folder, "sub", "a.bin"), folder))
        for bad in (folder, os.path.join(folder, ".."), os.path.join(folder, "..", "victim"),
                    "/etc/passwd", os.path.join(link, "victim"), ""):
            self.assertFalse(dlm.inside(bad, folder), bad)
        self.assertEqual(dlm.top_entry([{"path": os.path.join(folder, "Show", "e1.mkv")}], folder),
                         os.path.join(folder, "Show"))
        for files in ([{"path": os.path.join(folder, "..", "x")}], [{"path": "[METADATA]abc"}],
                      [{"path": "/etc/passwd"}], [], None):
            self.assertEqual(dlm.top_entry(files, folder), "", files)

    def test_a_reported_path_outside_the_folder_is_never_touched(self):
        # What a hostile torrent name or yt-dlp line could have set before.
        base = os.path.join(ROOT, "victimtest")
        folder = os.path.join(base, "dl")
        os.makedirs(folder, exist_ok=True)
        victim = os.path.join(base, "victim.txt")
        with open(victim, "w") as f:
            f.write("keep me")
        fake = types.SimpleNamespace(target_path=dlm.Daemon.target_path)
        for path in (os.path.join(folder, "..", "victim.txt"), victim):
            it = {"id": "x", "kind": "torrent", "dir": folder, "path": path, "name": "victim.txt"}
            self.assertEqual(dlm.Daemon.target_path(it), "")
            dlm.Daemon.delete_files(fake, it)
            self.assertTrue(os.path.exists(victim), path)
        own = os.path.join(folder, "mine.bin")
        with open(own, "w") as f:
            f.write("x")
        # Nothing says the download wrote it: it stays.
        dlm.Daemon.delete_files(fake, {"id": "y", "kind": "file", "dir": folder, "path": own, "name": "mine.bin"})
        self.assertTrue(os.path.exists(own))
        dlm.Daemon.delete_files(fake, {"id": "y", "kind": "file", "dir": folder, "path": own, "name": "mine.bin",
                                       "files": [dlm.stamp(own)]})
        self.assertFalse(os.path.exists(own))

    def test_same_origin(self):
        yes = [("https://a.com/x", "https://a.com/y"), ("https://a.com/x", "https://A.com:443/y"),
               ("http://a.com/x", "https://a.com/y"), ("http://a.com:8080/x", "http://a.com:8080/z")]
        no = [("https://a.com/x", "http://a.com/x"), ("https://a.com/x", "https://b.com/x"),
              ("https://a.com/x", "https://a.com:8443/x"), ("http://a.com:8080/x", "https://a.com/x"),
              ("http://a.com/x", "http://a.com.evil/x"), ("https://a.com/x", "ftp://a.com/x"),
              ("https://a.com/x", "https://a.com:bad/x"), ("", "")]
        for a, b in yes:
            self.assertTrue(dlm.same_origin(a, b), (a, b))
        for a, b in no:
            self.assertFalse(dlm.same_origin(a, b), (a, b))

    def test_aria2_never_gets_cookies_headers_or_a_web_login(self):
        fake = types.SimpleNamespace(settings=dict(dlm.DEFAULT_SETTINGS))
        it = {"id": "a", "gid": "1", "kind": "file", "dir": ROOT, "name": "x.bin", "url": "https://a.com/x.bin",
              "cookies": "sid=1", "headers": ["X-Token: 2"], "password": "pw",
              "opts": {"user": "u", "referer": "https://a.com/"}}
        o = dlm.Daemon.aria2_options(fake, it)
        self.assertNotIn("header", o)
        for key in ("http-user", "http-passwd", "ftp-user", "ftp-passwd"):
            self.assertNotIn(key, o)
        self.assertEqual(o["referer"], "https://a.com/")
        it["url"] = "ftp://a.com/x.bin"          # FTP has no redirects: its login stays with aria2
        o = dlm.Daemon.aria2_options(fake, it)
        self.assertEqual((o["ftp-user"], o["ftp-passwd"]), ("u", "pw"))
        self.assertNotIn("header", o)

    def test_remove_deletes_only_what_the_download_wrote(self):
        folder = os.path.join(ROOT, "owned")
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)

        def put(*parts):
            path = os.path.join(folder, *parts)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("x" * 10)
            return path

        fake = types.SimpleNamespace(target_path=dlm.Daemon.target_path)
        # A video: its own file goes, files that only share its name stay.
        movie, keep1, keep2 = put("Clip [x1].mp4"), put("Clip [x1].en.vtt"), put("Clip [x1].f137.mp4")
        temp = os.path.join(folder, ".dlm-video-v1")
        os.makedirs(temp)
        part = os.path.join(temp, "Clip [x1].f140.m4a.part")
        open(part, "w").close()
        dlm.Daemon.delete_files(fake, {"id": "v1", "kind": "video", "dir": folder, "path": movie,
                                       "name": "Clip [x1].mp4", "files": [dlm.stamp(movie)]})
        self.assertFalse(os.path.exists(movie))
        self.assertFalse(os.path.exists(temp))
        self.assertTrue(os.path.exists(keep1) and os.path.exists(keep2))
        # A file replaced since it finished isn't the download's any more.
        mine = put("mine.iso")
        record = dlm.stamp(mine)
        os.unlink(mine)
        put("mine.iso")
        dlm.Daemon.delete_files(fake, {"id": "f1", "kind": "file", "dir": folder, "path": mine,
                                       "name": "mine.iso", "status": "done", "total": 10, "files": [record]})
        self.assertTrue(os.path.exists(mine))
        # A finished torrent: its files go; a file of yours in its folder stays, and so does the folder.
        e1, e2, notes = put("Show", "e1.mkv"), put("Show", "s", "e2.mkv"), put("Show", "notes.txt")
        show = os.path.join(folder, "Show")
        dlm.Daemon.delete_files(fake, {"id": "t1", "kind": "torrent", "dir": folder, "path": show,
                                       "name": "Show", "files": [dlm.stamp(e1), dlm.stamp(e2)]})
        self.assertFalse(os.path.exists(e1) or os.path.exists(e2) or os.path.exists(os.path.join(show, "s")))
        self.assertTrue(os.path.exists(notes))
        # An unfinished one (aria2's control file is there): its listed files and the control file go.
        e3, control = put("Movie", "m.mkv"), put("Movie.aria2")
        dlm.Daemon.delete_files(fake, {"id": "t2", "kind": "torrent", "dir": folder,
                                       "path": os.path.join(folder, "Movie"), "name": "Movie",
                                       "files": [[e3, 0, 0]]})
        self.assertFalse(os.path.exists(e3) or os.path.exists(control) or os.path.exists(os.path.join(folder, "Movie")))
        # Fetched here: the part file goes only when this download made it.
        partial = put("big.bin" + dlm.PART_SUFFIX)
        item = {"id": "s1", "kind": "file", "dir": folder, "name": "big.bin", "engine": "self", "partMade": False}
        dlm.Daemon.delete_files(fake, item)
        self.assertTrue(os.path.exists(partial))
        item["partMade"] = True
        dlm.Daemon.delete_files(fake, item)
        self.assertFalse(os.path.exists(partial))
        # aria2 still writing: the file and its control file go; with no control file, nothing does.
        half, ctl = put("half.bin"), put("half.bin.aria2")
        dlm.Daemon.delete_files(fake, {"id": "a1", "kind": "file", "dir": folder, "path": half, "name": "half.bin"})
        self.assertFalse(os.path.exists(half) or os.path.exists(ctl))
        lone = put("lone.bin")
        dlm.Daemon.delete_files(fake, {"id": "a2", "kind": "file", "dir": folder, "path": lone, "name": "lone.bin"})
        self.assertTrue(os.path.exists(lone))
        # Finished before downloads kept a record: kept whatever its size, and named for the user.
        for total in (11, 10):
            old = {"id": "o1", "kind": "file", "dir": folder, "path": lone,
                   "name": "lone.bin", "status": "done", "total": total}
            dlm.Daemon.delete_files(fake, old)
            self.assertTrue(os.path.exists(lone))
            self.assertEqual(dlm.unrecorded(old), lone)
        old = {"id": "o2", "kind": "video", "dir": folder, "name": "lone.bin", "status": "done"}
        dlm.Daemon.delete_files(fake, old)
        self.assertTrue(os.path.exists(lone))
        self.assertEqual(dlm.unrecorded(old), lone)
        # Downloads with a record, unfinished ones and missing files aren't named.
        self.assertEqual(dlm.unrecorded(dict(old, files=[])), "")
        self.assertEqual(dlm.unrecorded(dict(old, status="paused")), "")
        self.assertEqual(dlm.unrecorded(dict(old, name="gone.bin")), "")

    def test_begun_by_aria2_stays_with_aria2(self):
        folder = os.path.join(ROOT, "begun")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "big.iso")
        it = {"kind": "file", "dir": folder, "path": path, "name": "big.iso"}
        self.assertFalse(dlm.aria2_started(it))
        for p in (path, path + ".aria2"):
            open(p, "w").close()
        self.assertTrue(dlm.aria2_started(it))
        self.assertFalse(dlm.aria2_started(dict(it, path=os.path.join(ROOT, "elsewhere.iso"))))

    def test_a_finished_fetch_never_overwrites(self):
        folder = os.path.join(ROOT, "place")
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, "a.tar.gz")
        with open(target, "w") as f:
            f.write("yours")
        part = target + dlm.PART_SUFFIX
        with open(part, "w") as f:
            f.write("new")
        final = dlm.place_file(part, target)
        self.assertEqual(final, os.path.join(folder, "a.tar.1.gz"))
        with open(target) as f:
            self.assertEqual(f.read(), "yours")
        self.assertFalse(os.path.exists(part))

    def test_checksums(self):
        path = os.path.join(ROOT, "sum.bin")
        with open(path, "wb") as f:
            f.write(SMALL)
        self.assertTrue(dlm.checksum_ok(path, "sha-256=" + sha(SMALL)))
        self.assertTrue(dlm.checksum_ok(path, "md5=" + hashlib.md5(SMALL).hexdigest()))
        self.assertTrue(dlm.checksum_ok(path, "adler32=%08x" % zlib.adler32(SMALL)))
        self.assertFalse(dlm.checksum_ok(path, "sha-256=" + "0" * 64))
        self.assertFalse(dlm.checksum_ok(path, "nope=1"))

    def test_ytdlp_gets_no_secrets_on_its_command_line(self):
        os.makedirs(dlm.RUNTIME_DIR, mode=0o700, exist_ok=True)
        fake = types.SimpleNamespace(ytdlp="yt-dlp", ffmpeg="ffmpeg", settings={
            "proxy": "http://u:pw@127.0.0.1:3128", "videoCookies": "", "speedLimit": 0})
        fake.ytdlp_options = types.MethodType(dlm.Daemon.ytdlp_options, fake)
        it = {"id": "vid1", "dir": DL, "url": "https://example.test/watch?v=1&token=T0KEN",
              "opts": {"referer": "https://example.test/page?session=S3SS"}}
        argv = dlm.Daemon.video_argv(fake, it, "m4rk")
        line = " ".join(argv)
        for secret in ("T0KEN", "S3SS", "pw@"):
            self.assertNotIn(secret, line)
        self.assertIn("after_move:[dlm-m4rk-file] %(filepath)j", argv)
        self.assertEqual(argv[-2:], ["--batch-file", "-"])
        conf = argv[argv.index("--config-locations") + 1]
        self.assertEqual(os.stat(conf).st_mode & 0o777, 0o600)
        with open(conf) as f:
            text = f.read()
        os.unlink(conf)
        self.assertIn("S3SS", text)
        self.assertIn("pw@", text)

    def test_ytdlp_lines_are_json(self):
        # A line break in a title arrives escaped, inside one line of output.
        self.assertEqual(dlm.json_text('"two\\nlines"'), "two\nlines")
        self.assertEqual(dlm.json_text("NA"), "")
        self.assertEqual(dlm.json_text("123"), "")

    def test_filesystem_of_a_folder(self):
        info = "\n".join([
            "22 1 0:21 / / rw,relatime shared:1 - btrfs /dev/mapper/root rw",
            "40 22 259:3 / /mnt/windows rw,relatime - ntfs3 /dev/nvme0n1p3 rw,uid=1000",
            "41 22 0:50 / /media/my\\040stick rw - exfat /dev/sdb1 rw",
        ])
        self.assertEqual(dlm.fs_type("/mnt/windows/Games/x.iso", info), "ntfs3")
        self.assertEqual(dlm.fs_type("/mnt/windowsX/y", info), "btrfs")
        self.assertEqual(dlm.fs_type("/media/my stick/a", info), "exfat")
        self.assertEqual(dlm.fs_type("/proc/self"), "proc")

    def test_written_in_order_where_files_cant_have_holes(self):
        fake = types.SimpleNamespace(settings=dict(dlm.DEFAULT_SETTINGS), target_path=dlm.Daemon.target_path)
        it = {"id": "a", "gid": "1", "kind": "file", "dir": "/mnt/windows", "name": "big.7z", "opts": {}}
        real = dlm.fs_type
        try:
            dlm.fs_type = lambda path, mountinfo=None: "ntfs3"
            self.assertEqual(dlm.Daemon.aria2_options(fake, it).get("stream-piece-selector"), "inorder")
            dlm.fs_type = lambda path, mountinfo=None: "btrfs"
            self.assertNotIn("stream-piece-selector", dlm.Daemon.aria2_options(fake, it))
        finally:
            dlm.fs_type = real

    def test_space_check(self):
        self.assertEqual(dlm.space_problem(ROOT, 1024), "")
        self.assertEqual(dlm.space_problem(ROOT, -1), "")
        self.assertEqual(dlm.space_problem(os.path.join(ROOT, "not", "made", "yet"), 1024), "")
        msg = dlm.space_problem(ROOT, 1 << 55)
        self.assertTrue(msg.startswith("Not enough space: needs "), msg)
        # What a partial file already holds counts as downloaded.
        self.assertEqual(dlm.space_problem(ROOT, 1 << 55, have=(1 << 55) - 1024), "")
        self.assertEqual(dlm.space_problem(ROOT, 1 << 55, done=(1 << 55) - 1024), "")

    def test_partial_on_disk(self):
        path = os.path.join(ROOT, "partial.bin")
        with open(path, "wb") as f:
            f.write(b"x" * 65536)
        try:
            self.assertEqual(dlm.partial_on_disk(path), 0)      # not ours: no control file
            open(path + ".aria2", "wb").close()
            self.assertGreaterEqual(dlm.partial_on_disk(path), 65536)
            self.assertEqual(dlm.partial_on_disk(""), 0)
            self.assertEqual(dlm.partial_on_disk(os.path.join(ROOT, "missing.bin")), 0)
        finally:
            for p in (path, path + ".aria2"):
                os.remove(p)

    def test_disk_errors_say_why(self):
        log = ("2026-12-06 19:24:22 [ERROR] [WrDiskCacheEntry.cc:83] Error when trying to flush write cache\n"
               "Exception: [AbstractDiskWriter.cc:459] errNum=22 errorCode=17 Failed to write into the file "
               "/mnt/windows/big.7z, cause: Invalid argument\n")
        self.assertEqual(dlm.explain_error("17", "Write disk cache flush failure index=148379",
                                           "/mnt/windows/big.7z", log),
                         "Couldn't write to the drive: Invalid argument")
        self.assertEqual(dlm.explain_error("17", "x", "/somewhere/else", log), "Couldn't write to the drive")
        self.assertEqual(dlm.explain_error("3", "Resource not found", "/x", log), "Resource not found")

    def test_batch(self):
        self.assertEqual(dlm.expand_batch("http://h/f[1-3].jpg"),
                         ["http://h/f1.jpg", "http://h/f2.jpg", "http://h/f3.jpg"])
        self.assertEqual(dlm.expand_batch("http://h/f[08-10].jpg")[0], "http://h/f08.jpg")
        self.assertEqual(len(dlm.expand_batch("http://h/p[a-c][1-2]")), 6)
        self.assertEqual(dlm.expand_batch("http://h/i[0-10:5]"), ["http://h/i0", "http://h/i5", "http://h/i10"])
        with self.assertRaises(ValueError):
            dlm.expand_batch("http://h/f[1-5000]")
        self.assertEqual(dlm.expand_batch("http://h/plain"), ["http://h/plain"])

    def test_check_url(self):
        self.assertEqual(dlm.check_url(" http://h/a b "), "http://h/a%20b")
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "http://", "http://h/\r\nX: y", "", "ftp:/x"):
            with self.assertRaises(ValueError):
                dlm.check_url(bad)
        self.assertTrue(dlm.check_url("magnet:?xt=urn:btih:abc&dn=x").startswith("magnet:"))

    def test_settings_are_clamped(self):
        s = dlm.clean_settings({"maxActive": 999, "connections": "x", "speedLimit": -5,
                                "proxy": "http://evil host", "videoQuality": "rm -rf",
                                "schedule": {"start": "25:00", "stop": "7:05", "days": [1, 9, "x"]},
                                "catchTypes": "ZIP; exe <b>", "unknown": 1, "dir": "relative/path"})
        self.assertEqual(s["maxActive"], 20)
        self.assertEqual(s["connections"], 16)
        self.assertEqual(s["speedLimit"], 0)
        self.assertEqual(s["proxy"], "")
        self.assertEqual(s["videoQuality"], "best")
        self.assertEqual(s["schedule"]["start"], "02:00")
        self.assertEqual(s["schedule"]["stop"], "07:05")
        self.assertEqual(s["schedule"]["days"], [1])
        self.assertEqual(s["catchTypes"], "zip exe b")
        self.assertNotIn("unknown", s)
        self.assertEqual(s["dir"], "~/Downloads")

    def test_cookies_and_headers(self):
        self.assertEqual(dlm.clean_cookies([{"name": "a", "value": "1"}, {"name": "b c", "value": "2"},
                                            {"name": "d", "value": "x\r\nInjected: 1"}]), "a=1")
        self.assertEqual(dlm.clean_header_value("ok\r\nX-Evil: 1"), "")

    def test_category_and_rate(self):
        self.assertEqual(dlm.category_of("movie.MKV"), "video")
        self.assertEqual(dlm.category_of("setup.AppImage"), "programs")
        self.assertEqual(dlm.category_of("noext"), "other")
        self.assertEqual(dlm.parse_rate("2M"), 2 * 1024 * 1024)
        self.assertEqual(dlm.parse_rate("512k"), 512 * 1024)
        self.assertEqual(dlm.parse_rate("0"), 0)

    def test_markup_is_escaped(self):
        self.assertEqual(dlm.markup_escape('<img src="x">&'), '&lt;img src="x"&gt;&amp;')

    def test_extension_id_matches_key(self):
        ext = dlm.extension_id()
        self.assertRegex(ext, r"^[a-p]{32}$")


class Daemon(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.base = start_server()
        os.makedirs(dlm.CONFIG_DIR, mode=0o700, exist_ok=True)
        with open(dlm.SETTINGS_FILE, "w") as f:
            json.dump({"dir": DL, "notify": False, "clipboard": False, "connections": 8}, f)
        cls.start()

    @classmethod
    def start(cls):
        cls.proc = subprocess.Popen(["/usr/bin/python3", "-B", os.path.join(BACKEND, "dlm.py"), "serve"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(100):
            if os.path.exists(dlm.SOCKET_PATH):
                try:
                    dlm.request({"cmd": "ping"}, autostart=False)
                    return
                except (ConnectionError, OSError):
                    pass
            time.sleep(0.1)
        raise RuntimeError("daemon did not start: %s" % cls.proc.stderr.read(4000))

    @classmethod
    def stop(cls):
        try:
            dlm.request({"cmd": "shutdown"}, autostart=False)
        except (ConnectionError, OSError):
            pass
        try:
            cls.proc.wait(20)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    @classmethod
    def tearDownClass(cls):
        cls.stop()
        cls.httpd.shutdown()

    def setUp(self):
        Server.slow = False

    def call(self, **req):
        reply = dlm.request(req, autostart=False, timeout=60)
        self.assertTrue(reply.get("ok"), reply)
        return reply

    def item(self, iid):
        for it in self.call(cmd="status")["items"]:
            if it["id"] == iid:
                return it
        return None

    def wait(self, iid, pred, timeout=60):
        deadline = time.time() + timeout
        it = None
        while time.time() < deadline:
            it = self.item(iid)
            if it and pred(it):
                return it
            time.sleep(0.2)
        self.fail("timed out; last state %r" % (it,))

    def add(self, url, **extra):
        return self.call(cmd="add", urls=[url], source="cli", **extra)["ids"]

    def test_download_completes(self):
        Server.ranges.clear()
        iid, = self.add(self.base + "/file.bin")
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertEqual(it["total"], len(BIG))
        self.assertEqual(file_sha(it["path"]), sha(BIG))
        self.assertFalse(os.path.exists(it["path"] + ".aria2"))
        starts = {s for p, s in Server.ranges if p == "/file.bin"}
        self.assertGreater(len(starts), 1, "expected several connections, got ranges %r" % starts)

    def test_probe_reads_disposition(self):
        r = self.call(cmd="probe", url=self.base + "/cd")
        self.assertEqual(r["name"], "résumé.pdf")
        self.assertEqual(r["size"], len(SMALL))
        self.assertTrue(r["resumable"])
        self.assertEqual(r["category"], "documents")
        page = self.call(cmd="probe", url=self.base + "/page.html")
        self.assertTrue(page["page"])

    def test_hostile_server_name_stays_in_folder(self):
        iid, = self.add(self.base + "/evil")
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertEqual(os.path.dirname(it["path"]), DL)
        self.assertEqual(os.path.basename(it["path"]), "bashrc")

    def test_cookies_stay_with_their_host(self):
        # A browser hands over cookies for 127.0.0.1; the server sends the download on
        # to "localhost". Neither the look before the download nor aria2 may take them along.
        Server.cookies.clear()
        r = self.call(cmd="probe", url=self.base + "/hop/cd", cookies="sid=s3cret")
        self.assertEqual(r["name"], "résumé.pdf")
        iid, = self.call(cmd="add", urls=[self.base + "/hop/noresume.bin"], source="browser",
                         cookies="sid=s3cret")["ids"]
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        sent = [(h.split(":")[0], c) for h, c in Server.cookies]
        self.assertIn(("127.0.0.1", "sid=s3cret"), sent)
        self.assertTrue(any(h == "localhost" for h, _ in sent), sent)
        self.assertEqual([c for h, c in sent if h == "localhost" and c], [], sent)

    def test_needed_cookies_and_logins_never_leave_their_origin(self):
        # The file needs the cookie (or login), so the engine fetches it itself.
        Server.log.clear()
        iid, = self.call(cmd="add", urls=[self.base + "/p/file.bin"], source="browser", cookies="sid=s3cret")["ids"]
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertEqual(file_sha(it["path"]), sha(BIG))
        self.assertFalse(os.path.exists(it["path"] + dlm.PART_SUFFIX))
        # /flip/ answers the look before the download with the file, then
        # sends the download itself to another host: nothing may go along.
        for creds in ({"cookies": "sid=s3cret"}, {"user": "u", "password": "pw"}):
            Server.log.clear()
            iid, = self.call(cmd="add", urls=[self.base + "/flip/noresume.bin"], source="cli", **creds)["ids"]
            it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
            self.assertEqual(it["status"], "done", it.get("error"))
            with open(it["path"], "rb") as f:
                self.assertEqual(f.read(), SMALL)
            away = [r for r in Server.log if r[1].startswith("localhost")]
            self.assertTrue(away, Server.log)
            self.assertEqual([r for r in away if r[2] or r[3]], [], Server.log)
            self.assertTrue(any(r[2] or r[3] for r in Server.log if r[1].startswith("127.0.0.1")))

    def test_fetched_here_pauses_and_resumes(self):
        Server.slow = True
        Server.ranges.clear()
        iid, = self.call(cmd="add", urls=[self.base + "/p/slow.bin"], source="cli", cookies="sid=s3cret")["ids"]
        self.wait(iid, lambda i: i["done"] > 200000)
        self.call(cmd="pause", ids=[iid])
        it = self.wait(iid, lambda i: i["status"] == "paused")
        before = it["done"]
        time.sleep(1)
        self.assertEqual(self.item(iid)["done"], before, "a paused download kept going")
        Server.slow = False
        self.call(cmd="resume", ids=[iid])
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertEqual(file_sha(it["path"]), sha(BIG))
        self.assertTrue(any(p.startswith("/p/slow.bin") and start > 0 for p, start in Server.ranges), Server.ranges)

    def test_a_torrent_behind_cookies(self):
        Server.log.clear()
        iid, = self.call(cmd="add", urls=[self.base + "/p/t.torrent"], source="cli", cookies="sid=s3cret")["ids"]
        it = self.wait(iid, lambda i: i["gid"] and i["status"] in ("active", "queued", "error"), timeout=20)
        self.assertNotEqual(it["status"], "error", it.get("error"))
        asked = [r for r in Server.log if r[0] == "/p/t.torrent"]
        self.assertTrue(asked)
        self.assertTrue(all(r[2] == "sid=s3cret" for r in asked), asked)   # aria2 never asked bare
        # aria2 keeps no copy of it in the download folder.
        self.assertEqual([f for f in os.listdir(DL) if re.fullmatch(r"[0-9a-f]{40}\.torrent", f)], [])
        self.call(cmd="remove", ids=[iid])

    def test_pause_and_resume(self):
        Server.slow = True
        iid, = self.add(self.base + "/slow.bin", connections=2)
        self.wait(iid, lambda i: i["done"] > 200000)
        self.call(cmd="pause", ids=[iid])
        self.wait(iid, lambda i: i["status"] == "paused")
        time.sleep(1.5)  # one more poll brings in what was on the wire
        before = self.item(iid)["done"]
        time.sleep(2)
        self.assertEqual(self.item(iid)["done"], before, "a paused download kept going")
        # aria2 keeps the last speed of a paused job; the bar must not show it.
        self.assertEqual(self.item(iid)["speed"], 0)
        self.assertEqual(self.call(cmd="status")["global"]["down"], 0)
        Server.slow = False
        self.call(cmd="resume", ids=[iid])
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertEqual(file_sha(it["path"]), sha(BIG))

    def test_survives_daemon_restart(self):
        Server.slow = True
        Server.ranges.clear()
        iid, = self.add(self.base + "/slow.bin?restart", connections=2)
        it = self.wait(iid, lambda i: i["done"] > 300000 and i.get("path"))
        type(self).stop()
        with open(dlm.ITEMS_FILE) as f:
            saved = {i["id"]: i for i in json.load(f)["items"]}
        self.assertIn(saved[iid]["status"], ("active", "queued"))
        self.assertNotIn("speed", saved[iid])
        Server.ranges.clear()
        Server.slow = False
        type(self).start()
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertEqual(file_sha(it["path"]), sha(BIG))
        self.assertTrue(all(start > 0 for p, start in Server.ranges if "restart" in p),
                        "resumed download asked for byte 0 again: %r" % Server.ranges)

    def test_paused_progress_survives_restart(self):
        Server.slow = True
        iid, = self.add(self.base + "/slow.bin?keep", connections=2)
        self.wait(iid, lambda i: i["done"] > 200000 and i.get("path"))
        self.call(cmd="pause", ids=[iid])
        self.wait(iid, lambda i: i["status"] == "paused")
        time.sleep(1.5)
        before = self.item(iid)["done"]
        type(self).stop()
        Server.slow = False
        type(self).start()
        time.sleep(2.5)   # a couple of polls of the re-added, still paused job
        after = self.item(iid)
        self.assertEqual(after["status"], "paused")
        self.assertEqual(after["done"], before, "progress shown as lost after a restart")
        self.call(cmd="remove", ids=[iid], deleteFiles=True)

    def test_remove_deletes_partial_files(self):
        Server.slow = True
        iid, = self.add(self.base + "/slow.bin?rm", name="removeme.bin", connections=2)
        it = self.wait(iid, lambda i: i["done"] > 100000 and i.get("path"))
        path = it["path"]
        self.assertTrue(os.path.exists(path))
        self.call(cmd="remove", ids=[iid], deleteFiles=True)
        self.assertIsNone(self.item(iid))
        self.assertFalse(os.path.exists(path))
        self.assertFalse(os.path.exists(path + ".aria2"))

    def test_errors_are_reported(self):
        iid, = self.add(self.base + "/missing.zip", probe=False)
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "error")
        self.assertTrue(it["error"])
        self.call(cmd="retry", ids=[iid])
        it = self.wait(iid, lambda i: i["status"] in ("error",) and i["finished"] > 0)

    def test_batch_add(self):
        ids = self.call(cmd="add", urls=[self.base + "/b[1-3].bin"], source="cli", start="later")["ids"]
        self.assertEqual(len(ids), 3)
        self.assertTrue(all(self.item(i)["status"] == "later" for i in ids))
        self.call(cmd="startQueue")
        for i in ids:
            self.assertEqual(self.wait(i, lambda x: x["status"] in ("done", "error"))["status"], "done")

    def test_browser_links_are_literal(self):
        # A page's link with "[1-3]" in it is one address, a bad link is
        # skipped rather than sinking the rest, and a page can't name a
        # local .torrent file.
        torrent = os.path.join(os.environ["TMPDIR"], "x.torrent")
        r = self.call(cmd="add", source="browser", start="later",
                      urls=[self.base + "/b[1-3].bin", "javascript:alert(1)", torrent])
        self.assertEqual(len(r["ids"]), 1)
        self.assertTrue(self.item(r["ids"][0])["url"].endswith("/b%5B1-3%5D.bin")
                        or self.item(r["ids"][0])["url"].endswith("/b[1-3].bin"))
        reply = dlm.request({"cmd": "add", "source": "browser", "urls": ["javascript:alert(1)"]},
                            autostart=False, timeout=60)
        self.assertFalse(reply.get("ok"), reply)

    def test_same_name_is_renamed_not_overwritten(self):
        a, = self.add(self.base + "/again.bin")
        first = self.wait(a, lambda i: i["status"] == "done")
        b, = self.add(self.base + "/again.bin")
        second = self.wait(b, lambda i: i["status"] in ("done", "error"))
        self.assertEqual(second["status"], "done", second.get("error"))
        self.assertNotEqual(first["path"], second["path"])
        self.assertEqual(file_sha(first["path"]), sha(BIG))

    def test_checksum(self):
        good, = self.add(self.base + "/cd?good", checksum="sha-256=" + sha(SMALL))
        bad, = self.add(self.base + "/cd?bad", checksum="sha-256=" + "0" * 64)
        self.assertEqual(self.wait(good, lambda i: i["status"] in ("done", "error"))["status"], "done")
        self.assertEqual(self.wait(bad, lambda i: i["status"] in ("done", "error"))["status"], "error")

    def test_browser_capture_waits_for_the_card(self):
        result = {}

        def capture():
            result.update(dlm.request({"cmd": "capture", "url": self.base + "/cd?cap",
                                       "filename": "caught.pdf", "size": len(SMALL),
                                       "cookies": [{"name": "sid", "value": "s3cret"}]},
                                      autostart=False, timeout=60))
        t = threading.Thread(target=capture)
        t.start()
        pending = []
        for _ in range(50):
            pending = self.call(cmd="status")["pending"]
            if pending:
                break
            time.sleep(0.1)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["name"], "caught.pdf")
        self.assertNotIn("cookies", pending[0])
        self.call(cmd="decide", pid=pending[0]["pid"], action="start", name="kept.pdf")
        t.join(10)
        self.assertTrue(result.get("accepted"), result)
        it = self.wait(result["ids"][0], lambda i: i["status"] in ("done", "error"))
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertEqual(os.path.basename(it["path"]), "kept.pdf")
        with open(dlm.ITEMS_FILE) as f:
            self.assertNotIn("s3cret", f.read(), "cookies must be dropped once a download is done")

    def test_browser_can_take_it_back(self):
        result = {}
        t = threading.Thread(target=lambda: result.update(dlm.request(
            {"cmd": "capture", "url": self.base + "/cd?back", "filename": "x.pdf"},
            autostart=False, timeout=60)))
        t.start()
        for _ in range(50):
            pending = self.call(cmd="status")["pending"]
            if pending:
                break
            time.sleep(0.1)
        self.call(cmd="decide", pid=pending[0]["pid"], action="browser")
        t.join(10)
        self.assertFalse(result.get("accepted"))

    def test_waiting_cards_are_capped(self):
        replies = []

        def capture(n):
            replies.append(dlm.request({"cmd": "capture", "url": self.base + "/cd?cap%d" % n,
                                        "filename": "c%d.pdf" % n}, autostart=False, timeout=60))
        threads = [threading.Thread(target=capture, args=(n,)) for n in range(dlm.MAX_PENDING)]
        for t in threads:
            t.start()
        pending = []
        for _ in range(100):
            pending = self.call(cmd="status")["pending"]
            if len(pending) == dlm.MAX_PENDING:
                break
            time.sleep(0.1)
        self.assertEqual(len(pending), dlm.MAX_PENDING)
        over = dlm.request({"cmd": "capture", "url": self.base + "/cd?over", "filename": "over.pdf"},
                           autostart=False, timeout=10)
        self.assertFalse(over.get("accepted"), over)
        for p in pending:
            self.call(cmd="decide", pid=p["pid"], action="cancel")
        for t in threads:
            t.join(10)
        self.assertEqual(len(replies), dlm.MAX_PENDING)

    def test_too_big_for_the_drive_is_refused(self):
        # Looked at first, so the size is known before aria2 starts.
        iid, = self.add(self.base + "/huge.bin")
        it = self.wait(iid, lambda i: i["status"] == "error", timeout=20)
        self.assertTrue(it["error"].startswith("Not enough space"), it["error"])
        # Named, so not looked at: aria2 learns the size and is stopped.
        iid, = self.add(self.base + "/huge2.bin", name="huge2.bin")
        it = self.wait(iid, lambda i: i["status"] == "error", timeout=30)
        self.assertTrue(it["error"].startswith("Not enough space"), it["error"])
        # Added paused, its size known: it stays paused until it is resumed.
        iid, = self.add(self.base + "/huge3.bin", start="paused")
        it = self.wait(iid, lambda i: i["status"] == "paused" and i["total"] > 0, timeout=20)
        time.sleep(1.5)
        it = self.wait(iid, lambda i: True)
        self.assertEqual(it["status"], "paused", it["error"])
        self.call(cmd="resume", ids=[iid])
        it = self.wait(iid, lambda i: i["status"] == "error", timeout=30)
        self.assertTrue(it["error"].startswith("Not enough space"), it["error"])

    def test_settings_reach_aria2(self):
        self.call(cmd="settings", patch={"speedLimit": 1048576, "maxActive": 2})
        s = self.call(cmd="status")["settings"]
        self.assertEqual(s["speedLimit"], 1048576)
        self.call(cmd="settings", patch={"speedLimit": 0, "maxActive": 3})

    def test_video_with_ytdlp(self):
        if not dlm.find_tool("yt-dlp"):
            self.skipTest("yt-dlp not installed")
        iid, = self.add(self.base + "/clip.mp4", video=True, format="best")
        it = self.wait(iid, lambda i: i["status"] in ("done", "error"), timeout=120)
        self.assertEqual(it["status"], "done", it.get("error"))
        self.assertTrue(os.path.isfile(it["path"]), it)
        self.assertEqual(file_sha(it["path"]), sha(BIG[:300000]))

    def test_private_files(self):
        self.assertEqual(os.stat(dlm.RUNTIME_DIR).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(dlm.SOCKET_PATH).st_mode & 0o777, 0o600)
        conf = os.path.join(dlm.RUNTIME_DIR, "aria2.conf")
        self.assertEqual(os.stat(conf).st_mode & 0o777, 0o600)
        with open(conf) as f:
            secret = [l.split("=", 1)[1].strip() for l in f if l.startswith("rpc-secret=")][0]
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open("/proc/%s/cmdline" % pid, "rb") as f:
                        self.assertNotIn(secret.encode(), f.read())
                except OSError:
                    pass
        self.assertEqual(os.stat(dlm.ITEMS_FILE).st_mode & 0o777, 0o600)

    def test_bad_requests_dont_crash(self):
        s = socket.socket(socket.AF_UNIX)
        s.connect(dlm.SOCKET_PATH)
        s.sendall(b"not json\n[1,2]\n" + json.dumps({"id": 5, "cmd": "nope"}).encode() + b"\n")
        s.settimeout(5)
        data = s.recv(4096)
        s.close()
        self.assertIn(b'"ok": false', data)
        reply = dlm.request({"cmd": "add", "urls": ["file:///etc/passwd"]}, autostart=False)
        self.assertFalse(reply["ok"])
        reply = dlm.request({"cmd": "add", "urls": [self.base + "/x"], "dir": "relative"}, autostart=False)
        self.assertFalse(reply["ok"])
        self.call(cmd="ping")


class NativeHost(unittest.TestCase):
    def test_rejects_commands_outside_its_list(self):
        msg = json.dumps({"cmd": "remove", "ids": "all"}).encode()
        out = subprocess.run(["/usr/bin/python3", "-B", os.path.join(BACKEND, "dlm.py"), "native-host"],
                             input=len(msg).to_bytes(4, "little") + msg, capture_output=True, timeout=20).stdout
        reply = json.loads(out[4:4 + int.from_bytes(out[:4], "little")])
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], "not allowed")


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(ROOT, ignore_errors=True)
