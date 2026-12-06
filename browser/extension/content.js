// "Download video" button over web videos. Runs in every frame, so it stays
// small and quiet: one fixed-position button per document inside a closed
// shadow root, no page CSS, nothing else added to the page.
(() => {
  "use strict";

  const MIN_WIDTH = 200;
  const MIN_HEIGHT = 120;
  const THROTTLE_MS = 100;
  const HIDE_AFTER_MS = 2500;
  const MESSAGE_MS = 2000;
  const INSET = 8;
  const LABEL = "⬇ Download video";

  let host = null;      // element in the page; its shadow root holds the button
  let button = null;
  let video = null;     // the video the button is placed on
  let hideTimer = 0;
  let messageTimer = 0;
  let lastRun = 0;
  let trailing = 0;
  let lastX = 0;
  let lastY = 0;

  // The worker may be gone after an extension reload; this script then has
  // no extension to talk to, so every call is guarded.
  function send(message) {
    try {
      return chrome.runtime.sendMessage(message).catch(() => null);
    } catch (_) {
      return Promise.resolve(null);
    }
  }

  send({ type: "config" }).then((reply) => {
    if (reply && reply.videoButton) start();
  });

  function start() {
    const opts = { capture: true, passive: true };
    document.addEventListener("mousemove", onPointer, opts);
    document.addEventListener("mouseover", onPointer, opts);
    // Pointer left the window (or this frame): nothing more will move, so start the hide clock.
    document.addEventListener("mouseout", (e) => { if (!e.relatedTarget) scheduleHide(); }, opts);
    // Videos move under a still pointer while scrolling.
    window.addEventListener("scroll", () => { if (video) place(); }, opts);
    window.addEventListener("resize", () => { if (video) place(); }, { passive: true });
  }

  function onPointer(e) {
    lastX = e.clientX;
    lastY = e.clientY;
    const wait = THROTTLE_MS - (Date.now() - lastRun);
    if (wait <= 0) {
      check();
    } else if (!trailing) {
      // Trailing run so the last position before the pointer stops still counts.
      trailing = setTimeout(() => { trailing = 0; check(); }, wait);
    }
  }

  // elementsFromPoint, not e.target: site controls usually sit over the video.
  // Open shadow roots (web-component players) are searched too.
  function videoAt(root, x, y, depth) {
    for (const el of root.elementsFromPoint(x, y)) {
      if (el === host) continue;
      if (el instanceof HTMLVideoElement) return el;
      if (depth < 3 && el.shadowRoot && el.shadowRoot !== root) {
        const inner = videoAt(el.shadowRoot, x, y, depth + 1);
        if (inner) return inner;
      }
    }
    return null;
  }

  function overButton(x, y) {
    if (!button || !video) return false;
    const r = button.getBoundingClientRect();
    return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
  }

  function bigEnough(el) {
    const r = el.getBoundingClientRect();
    return r.width >= MIN_WIDTH && r.height >= MIN_HEIGHT;
  }

  function check() {
    lastRun = Date.now();
    if (overButton(lastX, lastY)) {
      cancelHide();
      return;
    }
    const found = videoAt(document, lastX, lastY, 0);
    if (found && bigEnough(found)) {
      cancelHide();
      show(found);
    } else {
      scheduleHide();
    }
  }

  function cancelHide() {
    clearTimeout(hideTimer);
    hideTimer = 0;
  }

  function scheduleHide() {
    if (!video || hideTimer) return;
    hideTimer = setTimeout(hide, HIDE_AFTER_MS);
  }

  function build() {
    host = document.createElement("omarchy-dlm-video-button");
    // Inline !important so page stylesheets can't move, hide or resize the host.
    // The host itself never takes the pointer; only the button inside does.
    const hostStyle = {
      all: "initial", position: "fixed", "z-index": "2147483647", top: "0px", left: "0px",
      width: "auto", height: "auto", margin: "0", padding: "0", border: "0",
      "pointer-events": "none", display: "none",
    };
    for (const [prop, value] of Object.entries(hostStyle)) host.style.setProperty(prop, value, "important");

    const root = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = `
      button {
        all: initial;
        pointer-events: auto;
        cursor: pointer;
        display: block;
        box-sizing: border-box;
        padding: 6px 11px;
        border-radius: 7px;
        border: 1px solid rgba(255, 255, 255, 0.18);
        background: rgba(20, 23, 30, 0.88);
        color: #f2f4f8;
        font: 600 13px/1.2 system-ui, -apple-system, "Segoe UI", sans-serif;
        white-space: nowrap;
        box-shadow: 0 2px 10px rgba(0, 0, 0, 0.35);
        backdrop-filter: blur(6px);
      }
      button:hover { background: rgba(20, 23, 30, 0.97); border-color: #4cc2ff; }
      button:focus-visible { outline: 2px solid #4cc2ff; outline-offset: 2px; }
    `;
    button = document.createElement("button");
    button.type = "button";
    button.textContent = LABEL;
    // Players often pause or seek on press: keep our clicks to ourselves.
    for (const type of ["pointerdown", "pointerup", "mousedown", "mouseup", "dblclick", "contextmenu"]) {
      button.addEventListener(type, (e) => e.stopPropagation());
    }
    button.addEventListener("click", onClick);
    root.append(style, button);
  }

  function show(el) {
    if (!host) build();
    if (!host.isConnected) document.documentElement.appendChild(host);
    video = el;
    host.style.setProperty("display", "block", "important");
    place();
  }

  function place() {
    if (!video || !video.isConnected) {
      hide();
      return;
    }
    const r = video.getBoundingClientRect();
    const top = Math.max(r.top, 0) + INSET;
    const right = Math.min(r.right, document.documentElement.clientWidth || window.innerWidth);
    const left = Math.max(right - INSET - button.offsetWidth, 0);
    host.style.setProperty("top", top + "px", "important");
    host.style.setProperty("left", left + "px", "important");
  }

  function hide() {
    cancelHide();
    video = null;
    if (host) host.style.setProperty("display", "none", "important");
  }

  async function onClick(e) {
    e.preventDefault();
    e.stopPropagation();
    if (!e.isTrusted) return;   // only a real click, never one a page script makes
    cancelHide();
    button.disabled = true;
    const reply = await send({ type: "video", url: location.href });
    button.disabled = false;
    button.textContent = reply && reply.ok ? "Sent to Downloads ✓" : "Downloads isn't running";
    place(); // the label width changed
    clearTimeout(messageTimer);
    messageTimer = setTimeout(() => {
      button.textContent = LABEL;
      if (video) place();
      scheduleHide();
    }, MESSAGE_MS);
  }
})();
