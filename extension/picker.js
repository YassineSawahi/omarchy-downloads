// "Download all links…": collects links and media from every frame of a tab,
// lets the user tick what they want, and sends one bulk `add` to Downloads.
// Every string from the page reaches the DOM through textContent only.
"use strict";

const MAX_LINKS_PER_FRAME = 5000; // a page with more is a link farm; keep the window responsive

const titleEl = document.getElementById("title");
const pageEl = document.getElementById("page");
const filterEl = document.getElementById("filter");
const listEl = document.getElementById("list");
const emptyEl = document.getElementById("empty");
const countEl = document.getElementById("count");
const errorEl = document.getElementById("error");
const downloadBtn = document.getElementById("download");

const tabId = Number(new URLSearchParams(location.search).get("tab"));
let pageUrl = "";
let items = [];   // {url, name, host, ext, checked}
let visible = []; // items passing the filter, in page order

// Runs inside the page (each frame), so it must not use anything from this file.
function collectLinks(limit) {
  const found = new Set();
  const add = (raw, protocols) => {
    if (!raw || found.size >= limit) return;
    let url;
    try {
      url = new URL(raw, document.baseURI);
    } catch (_) {
      return;
    }
    if (!protocols.includes(url.protocol)) return;
    url.hash = ""; // page.html#a and page.html#b are the same file
    found.add(url.href);
  };
  for (const a of document.querySelectorAll("a[href]")) {
    add(a.getAttribute("href"), ["http:", "https:", "ftp:", "magnet:"]);
  }
  for (const el of document.querySelectorAll("img[src], video[src], source[src]")) {
    add(el.getAttribute("src"), ["http:", "https:"]);
  }
  return [...found];
}

// Mirrors what the daemon's check_url accepts, because one bad link makes
// it reject the whole list.
function usable(url) {
  if (typeof url !== "string" || url.length > 16384 || /[\s\u0000-\u001f\u007f]/.test(url)) return false;
  return isDownloadableUrl(url) || url.startsWith("magnet:?");
}

function describe(url) {
  if (url.startsWith("magnet:")) {
    let name = "";
    try { name = new URLSearchParams(url.slice(url.indexOf("?") + 1)).get("dn") || ""; } catch (_) { /* no name */ }
    // Magnets have no file extension; count them as torrents so the
    // default "torrent" type keeps them.
    return { url, name: name || "Magnet link", host: "magnet", ext: "torrent", checked: true };
  }
  const host = new URL(url).host;
  return { url, name: urlPathName(url) || host, host, ext: extOfUrl(url), checked: true };
}

function wantedTypes() {
  return new Set(parseTypes(filterEl.value).map((t) => t.replace(/^\.+/, "")).filter(Boolean));
}

function render() {
  const types = wantedTypes();
  visible = types.size ? items.filter((it) => types.has(it.ext)) : items.slice();

  const rows = visible.map((it) => {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = it.checked;
    box.addEventListener("change", () => {
      it.checked = box.checked;
      updateCount();
    });
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = it.name;
    const host = document.createElement("span");
    host.className = "host";
    host.textContent = it.host;
    const label = document.createElement("label");
    label.title = it.url;
    label.append(box, name, host);
    const li = document.createElement("li");
    li.append(label);
    return li;
  });
  listEl.replaceChildren(...rows);

  const none = visible.length === 0;
  listEl.hidden = none;
  emptyEl.hidden = !none;
  if (none) {
    emptyEl.textContent = items.length
      ? "No links match these file types. Clear the box to see all " + items.length + "."
      : "No links found on this page.";
  }
  updateCount();
}

function selected() {
  return visible.filter((it) => it.checked);
}

function updateCount() {
  const n = selected().length;
  let text = n + " of " + visible.length + " selected";
  if (visible.length !== items.length) text += " · " + items.length + " found";
  countEl.textContent = text;

  downloadBtn.textContent = "Download " + n + (n === 1 ? " file" : " files");
  downloadBtn.disabled = n === 0 || n > MAX_ADD_URLS;
  if (n > MAX_ADD_URLS) showError("Downloads takes up to " + MAX_ADD_URLS + " links at a time: untick some.");
  else if (errorEl.dataset.kind === "limit") showError("");
}

function showError(text) {
  errorEl.textContent = text;
  errorEl.dataset.kind = text.startsWith("Downloads takes up to") ? "limit" : "";
}

function setAll(checked) {
  for (const it of visible) it.checked = checked;
  for (const box of listEl.querySelectorAll("input[type=checkbox]")) box.checked = checked;
  updateCount();
}

async function load() {
  if (!Number.isInteger(tabId) || tabId < 0) {
    showError("No tab was given to read links from.");
    return;
  }
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) {
    showError("That tab has been closed.");
    return;
  }
  pageUrl = tab.url || "";
  titleEl.textContent = "Links on " + (tab.title || "this page");
  try { pageEl.textContent = new URL(pageUrl).host; } catch (_) { pageEl.textContent = pageUrl; }

  // Fetch the type list while the frames are being read.
  const configPromise = getConfig().catch(() => null);

  let results;
  try {
    results = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: collectLinks,
      args: [MAX_LINKS_PER_FRAME],
    });
  } catch (e) {
    showError("Can't read this page's links: " + (e && e.message || e));
    render();
    return;
  }

  const seen = new Map();
  for (const frame of results || []) {
    for (const url of Array.isArray(frame.result) ? frame.result : []) {
      if (!seen.has(url) && usable(url)) seen.set(url, describe(url));
    }
  }
  items = [...seen.values()];

  const config = await configPromise;
  if (config && config.types.length) filterEl.value = config.types.join(" ");
  render();
  filterEl.focus();
}

let filterTimer = 0;
filterEl.addEventListener("input", () => {
  clearTimeout(filterTimer);
  filterTimer = setTimeout(render, 150);
});

document.getElementById("all").addEventListener("click", () => setAll(true));
document.getElementById("none").addEventListener("click", () => setAll(false));

downloadBtn.addEventListener("click", async () => {
  const urls = selected().map((it) => it.url);
  if (!urls.length || urls.length > MAX_ADD_URLS) return;
  downloadBtn.disabled = true;
  showError("");
  const reply = await callHost({
    cmd: "add",
    urls,
    referer: isWebUrl(pageUrl) ? pageUrl : "",
    start: "now",
  });
  noteReply(reply);
  if (reply.ok) {
    window.close();
    return;
  }
  showError(reply.noHost ? NOT_CONNECTED : "Downloads: " + reply.error);
  updateCount();
});

load();
