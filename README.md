# Downloads for Omarchy

A download manager in the Omarchy bar, in the spirit of Internet Download
Manager: many connections per file, pause and resume that survive restarts, a
queue with a schedule, speed limits, categories, torrents and magnet links,
video from web pages, clipboard watching, a command line, and a browser
extension that hands downloads over to it.

## What it does

- **The bar icon** shows the download speed while something runs, a thin
  progress line under the arrow, red while the browser waits for an answer, and
  a tick when a download finishes. Left click opens the panel, middle click
  pauses or resumes everything, right click opens Add.
- **The list** filters by active, waiting, done and failed, searches, and sets
  a speed limit for everything at once.
- **Add** looks at a link first (size, type, whether it can be resumed, whether
  it's already on the list), grabs the video on a page with the quality you
  pick, and takes a name, category, folder, connections, speed limit, checksum,
  referring page and login. Batch links like `file[01-20].jpg` expand.
- **Details** show which parts of the file are here and the servers in use,
  and let you change the speed limit or connections, move it in the queue, swap
  an expired link for a fresh one without losing what's downloaded, retry,
  download again, or remove it with or without its files.
- **Room on the drive** is checked before a download starts, and again once
  the server says how big it is: one that can't fit stops at once and says how
  much it needs and how much is free. On Windows-format drives (NTFS, exFAT,
  FAT) files are written front to back, because those drives fill any gap in
  a file with zeros first. When the drive refuses a write, the list says so in
  words, with the system's reason.
- **Settings**: download folder and per-category folders, downloads at once,
  connections, retries, speed and upload limits, torrent seeding, a schedule
  that starts the queue (and can pause it again), suspend or shut down when
  everything is done, browser catching, clipboard watching, video quality and
  sign-in, proxy, user agent, notifications.
- **The browser extension** (Chrome, Chromium, Brave, Edge, Vivaldi) catches
  downloads of the file types you choose and asks before starting them, puts a
  download button over videos playing on a page, adds right-click entries, and
  can pick links from a page to download in bulk.

## Install

```bash
omarchy pkg add aria2 yt-dlp ffmpeg zenity
omarchy plugin add https://github.com/YassineSawahi/omarchy-downloads --enable
```

That is enough for the bar and the panel: the widget starts the download
engine itself when it needs it.

For the browser, the `dlm` command and magnet links, run the setup once:

```bash
~/.config/omarchy/plugins/io.github.yassinesawahi.downloads/backend/dlm install
```

It adds:

- `~/.local/bin/dlm`, a link to the command line
- `~/.config/systemd/user/dlm.service`, which runs the engine
- a native messaging manifest for each Chromium-family browser that has a
  folder in `~/.config`, so the extension can talk to the engine
- `~/.local/share/applications/dlm.desktop`, a handler for magnet links and
  `.torrent` files. It becomes the default only if nothing else handles them.
  To choose it anyway:
  `xdg-mime default dlm.desktop x-scheme-handler/magnet application/x-bittorrent`

Then load the extension once: open `chrome://extensions`, turn on
**Developer mode**, press **Load unpacked**, and pick the plugin's `browser/extension`
folder (`~/.config/omarchy/plugins/io.github.yassinesawahi.downloads/browser/extension`).
Its ID is fixed by the key in its manifest, `bmjkjblmllcckgojelobhdfnaindjnon`,
and the engine's bridge only answers that ID.

### Dependencies

| Package | Used for |
|---------|----------|
| `aria2` | Files and torrents (required) |
| `yt-dlp` | Video from web pages |
| `ffmpeg` | Joining video and audio, audio-only downloads |
| `zenity` | The folder picker |
| `wl-clipboard`, `libnotify`, `python` | Clipboard, notifications, the engine (all part of Omarchy) |

The engine uses only Python's standard library.

## Use

Panel keys: arrows move, Enter opens details, Delete removes (press twice),
Space pauses or resumes, `a` adds, `s` opens settings, `p` pauses or resumes
all, `/` searches, Esc goes back.

```bash
dlm add URL… [-d DIR] [-o NAME] [-c CONNECTIONS] [--limit 2M] [--later|--paused] [--checksum sha-256=…]
dlm add --video URL [--quality best|2160|1440|1080|720|480|360|audio] [--playlist]
dlm ls
dlm pause ID…|all      dlm resume ID…|all      dlm retry ID…|all
dlm rm ID…|all [--files]
dlm limit 2M           # 0 for none
dlm status             # everything, as JSON
dlm start · dlm stop · dlm version
```

## How it works

`backend/dlm.py` is a small daemon. It runs `aria2c` for files and torrents and
`yt-dlp` for video, keeps the list, and serves the bar over a Unix socket in
`$XDG_RUNTIME_DIR/dlm/`. The bar widget only shows what the daemon reports and
sends what you do. The extension reaches the daemon through
`backend/dlm-native-host`, which the browser starts. It forwards only what the
extension needs (hand over a caught download, add links picked from a page,
open the Add page, read the catching settings): it can't remove or delete
anything, pause downloads or change settings.

Safety choices:

- aria2's control port listens on 127.0.0.1 only, on a random port, with a new
  secret each start. The secret is in a 0600 file, never on a command line.
- The control socket is 0600 in a 0700 folder, and the daemon also checks the
  connecting process's user.
- Settings and the list are 0600. Cookies, extra headers and passwords given
  for a download are dropped once it finishes, and never reach the bar.
- Cookies, extra headers and web logins never reach aria2, which would send
  them on to any host a redirect names. If the server hands out the same file
  without them, aria2 downloads it without them. If it needs them, the daemon
  downloads it itself (`dlm.py _fetch`, one connection), following redirects
  one hop at a time and sending them only to the link's own origin: the same
  host and port, never from https down to http. Once a redirect leaves that
  origin, they are dropped for the rest of the download.
- Addresses, referring pages and the proxy go to yt-dlp through stdin and a
  0600 file, never on a command line other users could read.
- Names from servers, torrents and pages are cleaned (no folders, control
  characters or direction overrides), so a file can't land outside its
  folder, and an existing file is never overwritten. Opening, showing and
  deleting files only ever touch paths inside the download's own folder.
- Removing a download with its files deletes only what it wrote: the files
  its engine reported, each checked to still be the same file (device and
  inode noted when it finished), and its own partial data (aria2's file while
  its control file is there, the daemon's `.dlm-part` file, a video's private
  temporary folder). Nothing is picked by its name, and a torrent's folder
  goes only once it is empty, so your own files in it stay.
- The card that asks about a browser download ignores the keyboard for a
  moment after it opens, so typing elsewhere can't start a download.
- Text from servers and pages is shown as plain text and escaped in
  notifications.
- The clipboard watcher skips copies that password managers mark as
  sensitive, and only offers links to files: nothing is downloaded until you
  say so. It can be switched off in Settings.
- The log (`~/.local/state/dlm/dlm.log`) has ids and host names, not full
  addresses or clipboard text.

## Files

| Path | Holds |
|------|-------|
| `~/.config/dlm/settings.json` | Settings |
| `~/.local/share/dlm/downloads.json` | The list |
| `~/.local/state/dlm/dlm.log` | Log |
| `$XDG_RUNTIME_DIR/dlm/` | Control socket, aria2's config |

## Tests

```bash
python3 -B tests/test_dlm.py
```

They run a real aria2 against a local test server: multi-connection
downloads, pause and resume, resume after a restart, hostile file names,
checksums, the free-space check, cookies and logins across redirects
(including a server that redirects the download but not the look before it),
removing only a download's own files, the browser hand-over, the extension bridge's allowlist, and
yt-dlp when it's installed.

## Remove

```bash
systemctl --user stop dlm.service
omarchy plugin remove io.github.yassinesawahi.downloads
rm -f ~/.local/bin/dlm ~/.config/systemd/user/dlm.service ~/.local/share/applications/dlm.desktop
rm -f ~/.config/*/NativeMessagingHosts/io.github.yassinesawahi.downloads.json \
      ~/.config/BraveSoftware/Brave-Browser/NativeMessagingHosts/io.github.yassinesawahi.downloads.json
systemctl --user daemon-reload
```

Remove the extension in `chrome://extensions`. Your settings and download list
stay in `~/.config/dlm` and `~/.local/share/dlm` until you delete those
folders; downloaded files are never touched.

## License

MIT
