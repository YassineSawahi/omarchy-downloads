// Service worker: catches downloads, runs the context menus, and answers the
// video button's content script. Classic worker so native.js can be shared
// with the popup and picker through a plain <script> tag.
"use strict";

importScripts("native.js");

const HANDED_BACK_MS = 60 * 1000;
const MAX_COOKIES = 300;

// ---------------------------------------------------------------- catching

// URLs we gave back to Chrome recently. Without this, a download the user sent
// back from the confirm card would be caught again if the site retries it.
const handedBack = new Map(); // url -> expiry time

function wasHandedBack(url) {
  const now = Date.now();
  for (const [u, until] of handedBack) {
    if (until <= now) handedBack.delete(u);
  }
  return handedBack.has(url);
}

function handBack(...urls) {
  const until = Date.now() + HANDED_BACK_MS;
  for (const u of urls) if (u) handedBack.set(u, until);
}

async function cookiesFor(url) {
  try {
    const all = await chrome.cookies.getAll({ url });
    return all.slice(0, MAX_COOKIES).map((c) => ({ name: c.name, value: c.value }));
  } catch (_) {
    return []; // ftp:// and odd URLs have no cookie store; send none
  }
}

// Cheap checks first, so ordinary downloads never wait on the native host.
async function shouldCatch(item, url) {
  if (item.incognito) return null; // private browsing stays private
  if (!isDownloadableUrl(url)) return null; // blob:, data:, file: can't be fetched by the daemon
  if (item.byExtensionId && item.byExtensionId === chrome.runtime.id) return null;
  if (wasHandedBack(url) || wasHandedBack(item.url)) return null;

  const { catchEnabled } = await chrome.storage.local.get({ catchEnabled: true });
  if (!catchEnabled) return null;

  const config = await getConfig();
  if (!config || !config.catch) return null;

  const name = baseName(item.filename);
  const ext = extOfName(name) || extOfUrl(url);
  if (!ext || !config.types.includes(ext)) return null;
  if (!(item.totalBytes <= 0 || item.totalBytes >= config.minBytes)) return null;
  return { name };
}

async function maybeCatch(item) {
  const url = item.finalUrl || item.url;
  const decision = await shouldCatch(item, url);
  if (!decision) return;

  let accepted = false;
  try {
    // Pause rather than cancel: if Downloads says no (or the user picks
    // "let the browser do it"), Chrome carries on from where it was.
    await chrome.downloads.pause(item.id);
    const reply = await callHost({
      cmd: "capture",
      url,
      filename: decision.name,
      referrer: item.referrer || "",
      cookies: await cookiesFor(url),
      userAgent: navigator.userAgent,
      size: item.totalBytes > 0 ? item.totalBytes : -1,
      mime: item.mime || "",
    }, CAPTURE_TIMEOUT_MS);
    noteReply(reply);
    accepted = reply.ok && reply.accepted === true;
  } catch (e) {
    console.warn("Downloads: capture failed", e);
  }

  if (accepted) {
    // Downloads owns it now: drop Chrome's copy and its row in the list.
    await chrome.downloads.cancel(item.id).catch(() => {});
    await chrome.downloads.erase({ id: item.id }).catch(() => {});
  } else {
    handBack(url, item.url);
    // Fails harmlessly if the user already resumed, cancelled or it finished.
    await chrome.downloads.resume(item.id).catch(() => {});
  }
}

chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
  // Answer at once: Chrome holds the download until every listener suggests,
  // and the decision below may wait minutes on the confirm card.
  suggest();
  maybeCatch(item).catch((e) => console.warn("Downloads: catch check failed", e));
});

// ---------------------------------------------------------- context menus

const MENU = {
  link: "dlm-link",
  image: "dlm-image",
  media: "dlm-media",
  pageVideo: "dlm-page-video",
  allLinks: "dlm-all-links",
};

function createMenus() {
  // removeAll first: onInstalled also fires on update and reload, and
  // creating an id that already exists is an error.
  chrome.contextMenus.removeAll(() => {
    void chrome.runtime.lastError;
    const items = [
      { id: MENU.link, title: "Download link with Downloads", contexts: ["link"] },
      {
        id: MENU.image, title: "Download image with Downloads", contexts: ["image"],
        targetUrlPatterns: ["http://*/*", "https://*/*"],
      },
      { id: MENU.media, title: "Download this video with Downloads", contexts: ["video", "audio"] },
      { id: MENU.pageVideo, title: "Grab video from this page", contexts: ["page"] },
      { id: MENU.allLinks, title: "Download all links…", contexts: ["page", "selection"] },
    ];
    for (const item of items) {
      chrome.contextMenus.create(item, () => {
        if (chrome.runtime.lastError) console.warn("Downloads: menu", item.id, chrome.runtime.lastError.message);
      });
    }
  });
}

chrome.runtime.onInstalled.addListener(createMenus);

function openPicker(tabId) {
  if (typeof tabId !== "number" || tabId < 0) return;
  chrome.windows.create({
    url: chrome.runtime.getURL("picker.html?tab=" + tabId),
    type: "popup",
    width: 620,
    height: 680,
  });
}

// The desktop panel is the feedback for a menu click; only failures need the badge.
async function menuPage(url, video, referer) {
  if (!url) return;
  const reply = await sendPage(url, video, referer);
  if (!reply.ok || !reply.shown) showProblem(pageResultText(reply));
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  const pageUrl = (tab && tab.url) || info.pageUrl || "";
  const referer = isWebUrl(pageUrl) ? pageUrl : "";

  switch (info.menuItemId) {
    case MENU.link:
      menuPage(info.linkUrl, false, referer);
      break;
    case MENU.image:
      if (isWebUrl(info.srcUrl)) menuPage(info.srcUrl, false, referer);
      break;
    case MENU.media:
      // A real file URL can be fetched directly; blob:/MediaSource players
      // can't, so hand the page to yt-dlp instead.
      if (isWebUrl(info.srcUrl)) menuPage(info.srcUrl, false, referer);
      else menuPage(info.frameUrl || info.pageUrl || pageUrl, true, referer);
      break;
    case MENU.pageVideo:
      menuPage(pageUrl, true, referer);
      break;
    case MENU.allLinks:
      openPicker(tab && tab.id);
      break;
  }
});

// ----------------------------------------------------------- content script

// Only the video button's two requests are served here. The popup and picker
// talk to the native host themselves, so a web page's content script can
// never reach `add` or `capture` through this listener.
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id || !msg || typeof msg !== "object") return false;

  if (msg.type === "config") {
    getConfig()
      .then((config) => sendResponse({ videoButton: Boolean(config && config.videoButton) }))
      .catch(() => sendResponse({ videoButton: false }));
    return true; // async response
  }

  if (msg.type === "video") {
    const url = typeof msg.url === "string" ? msg.url : "";
    if (!isWebUrl(url)) {
      sendResponse({ ok: false });
      return false;
    }
    const tabUrl = (sender.tab && sender.tab.url) || "";
    sendPage(url, true, isWebUrl(tabUrl) ? tabUrl : "")
      .then((reply) => sendResponse({ ok: Boolean(reply.ok && reply.shown) }))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }
  return false;
});

// Fresh config on every worker start: settings may have changed while it slept.
getConfig({ fresh: true }).catch(() => {});
