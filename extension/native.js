// Shared by the service worker (importScripts), the popup and the link picker.
// Everything that talks to the dlm native host lives here so the three agree
// on timeouts, error shapes and the badge.
"use strict";

const HOST_NAME = "io.github.yassinesawahi.downloads";
const CAPTURE_TIMEOUT_MS = 250 * 1000; // the daemon waits up to 240 s for the confirm card
const CALL_TIMEOUT_MS = 15 * 1000;     // covers the host autostarting the daemon (~10 s worst case)
const CONFIG_MAX_AGE_MS = 60 * 1000;
const CONFIG_RETRY_MS = 10 * 1000;     // after a failed config fetch, don't respawn the host on every frame
const MAX_ADD_URLS = 500;              // the host drops the whole list above this
const NOT_CONNECTED = "Not connected — run dlm install in a terminal, then reload this extension";

// One request on its own port, then disconnect. A port (not sendNativeMessage)
// because an open native port keeps the MV3 service worker alive (Chrome 105+),
// which the 4-minute capture wait needs.
// Always resolves: {ok:true, ...} on success, {ok:false, error, noHost?} otherwise.
// noHost means the host never answered (not installed, failed to start, or crashed).
function callHost(message, timeoutMs = CALL_TIMEOUT_MS) {
  return new Promise((resolve) => {
    let port = null;
    let settled = false;
    const timer = setTimeout(() => finish({ ok: false, error: "Downloads didn't answer in time" }), timeoutMs);

    function finish(reply) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (port) {
        try { port.disconnect(); } catch (_) { /* already gone */ }
      }
      resolve(reply);
    }

    try {
      port = chrome.runtime.connectNative(HOST_NAME);
    } catch (e) {
      finish({ ok: false, noHost: true, error: String(e && e.message || e) });
      return;
    }
    port.onMessage.addListener((reply) => {
      if (reply && typeof reply === "object") {
        finish(reply.ok === true ? reply : { ok: false, error: String(reply.error || "Downloads refused the request") });
      } else {
        finish({ ok: false, error: "Downloads sent an answer we can't read" });
      }
    });
    port.onDisconnect.addListener(() => {
      // Reading lastError also keeps Chrome from logging it as unchecked.
      const err = chrome.runtime.lastError;
      finish({ ok: false, noHost: true, error: (err && err.message) || "the native host closed without answering" });
    });
    try {
      port.postMessage(message);
    } catch (e) {
      finish({ ok: false, noHost: true, error: String(e && e.message || e) });
    }
  });
}

// The toolbar badge is the only place a failure can surface when no page of
// ours is open, so it carries the reason in its tooltip.
function showProblem(problem) {
  const base = "Downloads for Omarchy";
  try {
    chrome.action.setBadgeBackgroundColor({ color: "#d64545" });
    chrome.action.setBadgeText({ text: problem ? "!" : "" });
    chrome.action.setTitle({ title: problem ? base + "\n" + problem : base });
  } catch (_) { /* action API missing in an odd context: nothing to show */ }
}

// Update the badge from any host reply: a missing host is always worth
// flagging, a plain request error (bad link, etc.) is not a connection problem.
function noteReply(reply) {
  if (reply.ok) showProblem("");
  else if (reply.noHost) showProblem(NOT_CONNECTED);
}

function parseTypes(types) {
  return String(types || "").toLowerCase().split(/[\s,]+/).filter(Boolean);
}

let configInflight = null;
let configFailedAt = 0;

// Ask the daemon for its browser settings and cache them in storage.session
// (shared by the worker and our pages, gone when the browser closes).
// Returns the raw reply so callers can show why it failed.
function fetchConfig() {
  if (configInflight) return configInflight;
  configInflight = (async () => {
    const reply = await callHost({ cmd: "browser-config" });
    if (reply.ok) {
      configFailedAt = 0;
      const config = {
        catch: reply.catch === true,
        types: parseTypes(reply.types),
        minBytes: Number.isFinite(reply.minBytes) ? reply.minBytes : 0,
        videoButton: reply.videoButton === true,
        version: String(reply.version || ""),
        at: Date.now(),
      };
      await chrome.storage.session.set({ dlmConfig: config });
      showProblem("");
      return { ...reply, config };
    }
    configFailedAt = Date.now();
    await chrome.storage.session.remove("dlmConfig");
    // The config call is the health check, so any failure here means
    // "Downloads can't be reached" and earns the badge.
    showProblem(reply.noHost ? NOT_CONNECTED : "Downloads isn't answering: " + reply.error);
    return reply;
  })().finally(() => { configInflight = null; });
  return configInflight;
}

// Cached config, refreshed when older than a minute. null = can't reach Downloads.
async function getConfig({ fresh = false } = {}) {
  if (!fresh) {
    const { dlmConfig } = await chrome.storage.session.get("dlmConfig");
    if (dlmConfig && Date.now() - dlmConfig.at < CONFIG_MAX_AGE_MS) return dlmConfig;
    if (Date.now() - configFailedAt < CONFIG_RETRY_MS) return null;
  }
  const reply = await fetchConfig();
  return reply.ok ? reply.config : null;
}

// Open the "add download" card in the desktop panel.
async function sendPage(url, video, referer) {
  const reply = await callHost({ cmd: "page", url, video: Boolean(video), referer: referer || "" });
  noteReply(reply);
  return reply;
}

// A user-facing sentence for a `page` reply.
function pageResultText(reply) {
  if (reply.ok && reply.shown) return "Sent to Downloads ✓";
  if (reply.ok) return "Downloads got it, but its panel isn't on the bar to show it";
  if (reply.noHost) return NOT_CONNECTED;
  return "Downloads: " + reply.error;
}

function isWebUrl(url) {
  return /^https?:\/\//i.test(String(url || ""));
}

function isDownloadableUrl(url) {
  return /^(https?|ftp):\/\//i.test(String(url || ""));
}

function baseName(path) {
  const parts = String(path || "").split(/[\\/]/);
  return parts[parts.length - 1] || "";
}

// "Movie.Part1.MKV" -> "mkv"; "" when there is no extension.
function extOfName(name) {
  const m = /\.([A-Za-z0-9]{1,12})$/.exec(String(name || ""));
  return m ? m[1].toLowerCase() : "";
}

function urlPathName(url) {
  try {
    const path = new URL(url).pathname;
    try { return baseName(decodeURIComponent(path)); } catch (_) { return baseName(path); }
  } catch (_) {
    return "";
  }
}

function extOfUrl(url) {
  return extOfName(urlPathName(url));
}
