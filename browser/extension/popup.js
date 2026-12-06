// Toolbar popup: connection line, the catch switch, and two actions for the
// current tab. Text only ever goes in through textContent.
"use strict";

const statusEl = document.getElementById("status");
const catchBox = document.getElementById("catch");
const catchNote = document.getElementById("catch-note");
const grabBtn = document.getElementById("grab");
const linksBtn = document.getElementById("links");
const resultEl = document.getElementById("result");

let activeTab = null;

function setStatus(kind, ...parts) {
  statusEl.className = "status " + kind;
  statusEl.replaceChildren(...parts);
}

function code(text) {
  const el = document.createElement("code");
  el.textContent = text;
  return el;
}

function setResult(kind, text) {
  resultEl.className = "result " + kind;
  resultEl.textContent = text;
}

async function showConnection() {
  const reply = await fetchConfig(); // also sets or clears the toolbar badge
  if (reply.ok) {
    setStatus("ok", "Connected to Downloads " + reply.config.version);
    // The daemon has its own switch; say so, or the popup's switch looks broken.
    catchNote.textContent = reply.config.catch ? "" : "Turned off in the Downloads settings";
  } else if (reply.noHost) {
    setStatus("bad", "Not connected — run ", code("dlm install"),
      " in a terminal, then reload this extension");
  } else {
    setStatus("bad", "Downloads isn't answering: " + reply.error);
  }
}

async function initSwitch() {
  const { catchEnabled } = await chrome.storage.local.get({ catchEnabled: true });
  catchBox.checked = catchEnabled;
  catchBox.addEventListener("change", () => {
    chrome.storage.local.set({ catchEnabled: catchBox.checked });
  });
}

async function initActions() {
  [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = activeTab && activeTab.url;
  // chrome://, the web store and file pages have nothing Downloads can fetch.
  grabBtn.disabled = !isWebUrl(url);
  linksBtn.disabled = !(activeTab && activeTab.id >= 0) || !isWebUrl(url);
}

grabBtn.addEventListener("click", async () => {
  if (!activeTab || !isWebUrl(activeTab.url)) return;
  grabBtn.disabled = true;
  setResult("", "Sending…");
  const reply = await sendPage(activeTab.url, true, activeTab.url);
  setResult(reply.ok && reply.shown ? "ok" : "bad", pageResultText(reply));
  grabBtn.disabled = false;
});

linksBtn.addEventListener("click", async () => {
  if (!activeTab) return;
  await chrome.windows.create({
    url: chrome.runtime.getURL("picker.html?tab=" + activeTab.id),
    type: "popup",
    width: 620,
    height: 680,
  });
  window.close();
});

initSwitch();
initActions();
showConnection();
