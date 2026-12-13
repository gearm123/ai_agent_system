(function () {
  var script = document.currentScript;
  if (!script) return;
  var key = script.getAttribute("data-key") || "";
  if (!key) return;
  var identity = script.getAttribute("data-identity") || "";
  var context = script.getAttribute("data-context") || "";
  var modeAttribute = script.getAttribute("data-mode") || "";
  var targetSelector = script.getAttribute("data-target") || "";
  var source = script.src || "";
  var origin = source.slice(0, source.indexOf("/widget.js"));
  if (!origin) return;

  var ICON = '<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true" style="flex:none"><path d="M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9l-5 4v-4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>';
  var CLOSE_ICON = '<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true" style="flex:none"><path d="M6 6l12 12M18 6L6 18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';
  var CHEVRON = {
    right: '<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true" style="flex:none"><path d="M9 5l7 7-7 7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    left: '<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true" style="flex:none"><path d="M15 5l-7 7 7 7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
  };
  var MODES = ["bubble", "panel", "inline"];
  var primary = "#1f6b4a";
  var side = "right";
  var open = false;
  var wide = window.matchMedia("(min-width: 480px)");
  var parts = {};

  function remembered(name) {
    try { return sessionStorage.getItem(name) === "1"; } catch (error) { return false; }
  }

  function remember(name) {
    try { sessionStorage.setItem(name, "1"); } catch (error) { /* in-memory only */ }
  }

  function frameUrl(mode) {
    var query = new URLSearchParams();
    query.set("mode", mode);
    if (identity) query.set("identity", identity);
    if (context) query.set("context", context);
    return origin + "/c/" + encodeURIComponent(key) + "?" + query.toString();
  }

  function makeFrame() {
    var frame = document.createElement("iframe");
    frame.title = "Chat";
    frame.style.border = "0";
    frame.style.background = "#fff";
    return frame;
  }

  function ensureLoaded() {
    if (!parts.frame.src) parts.frame.src = frameUrl("bubble");
  }

  function setOpen(next) {
    open = next;
    if (open) ensureLoaded();
    parts.frame.style.display = open ? "block" : "none";
    if (parts.teaser && open) parts.teaser.style.display = "none";
    layout();
  }

  function startInline(target) {
    var frame = makeFrame();
    frame.style.width = "100%";
    frame.style.height = "100%";
    frame.style.display = "block";
    frame.src = frameUrl("embed");
    target.appendChild(frame);
  }

  function startBubble(config) {
    var root = document.createElement("div");
    root.style.position = "fixed";
    root.style.zIndex = "2147483000";
    root.style.bottom = "20px";
    root.style[side] = "20px";
    document.body.appendChild(root);

    var button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-label", config.launcher_label || (config.branding || {}).name || "Chat");
    button.style.cssText = "display:flex;align-items:center;justify-content:center;gap:8px;height:60px;min-width:60px;border:0;border-radius:30px;color:#fff;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.2);font:inherit;font-size:15px;font-weight:600;";
    button.style.background = primary;
    button.style.padding = config.launcher_label ? "0 20px" : "0";
    var glyph = document.createElement("span");
    glyph.style.cssText = "display:flex;flex:none;";
    glyph.innerHTML = ICON;
    button.appendChild(glyph);
    if (config.launcher_label) {
      var label = document.createElement("span");
      label.textContent = config.launcher_label;
      button.appendChild(label);
    }
    parts.glyph = glyph;
    root.appendChild(button);

    var frame = makeFrame();
    frame.style.display = "none";
    frame.style.position = "absolute";
    frame.style.bottom = "72px";
    frame.style[side] = "0";
    frame.style.boxShadow = "0 16px 40px rgba(0,0,0,.24)";
    root.appendChild(frame);

    var teaserKey = "widget-teaser:" + key;
    if (config.teaser_text && !remembered(teaserKey)) {
      var teaser = document.createElement("div");
      teaser.style.cssText = "position:absolute;bottom:72px;width:max-content;max-width:min(260px,calc(100vw - 96px));white-space:normal;padding:10px 30px 10px 14px;border-radius:14px;background:#fff;color:#1c1c1c;box-shadow:0 8px 24px rgba(0,0,0,.18);font:14px/1.4 'Segoe UI',Arial,sans-serif;cursor:pointer;";
      teaser.style[side] = "0";
      teaser.textContent = config.teaser_text;
      var dismiss = document.createElement("button");
      dismiss.type = "button";
      dismiss.setAttribute("aria-label", "Close");
      dismiss.textContent = "×";
      dismiss.style.cssText = "position:absolute;top:4px;right:6px;border:0;background:transparent;color:#6d6d6d;font-size:18px;line-height:1;cursor:pointer;";
      dismiss.addEventListener("click", function (event) {
        event.stopPropagation();
        teaser.style.display = "none";
        remember(teaserKey);
      });
      teaser.appendChild(dismiss);
      teaser.addEventListener("click", function () { remember(teaserKey); setOpen(true); });
      root.appendChild(teaser);
      parts.teaser = teaser;
    }

    parts.root = root;
    parts.button = button;
    parts.frame = frame;
    parts.kind = "bubble";
    button.addEventListener("click", function () { setOpen(!open); });
  }

  function startPanel(config) {
    var drawer = document.createElement("div");
    drawer.style.cssText = "position:fixed;top:0;bottom:0;z-index:2147483000;transition:transform .25s ease;";
    drawer.style[side] = "0";
    document.body.appendChild(drawer);

    var frame = makeFrame();
    frame.style.cssText += "display:none;width:100%;height:100%;box-shadow:0 0 32px rgba(0,0,0,.2);";
    drawer.appendChild(frame);

    var tab = document.createElement("button");
    tab.type = "button";
    tab.setAttribute("aria-label", config.launcher_label || (config.branding || {}).name || "Chat");
    tab.style.cssText = "position:absolute;top:50%;margin-top:-48px;min-height:96px;min-width:44px;border:0;color:#fff;cursor:pointer;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;padding:10px 6px;font:inherit;font-size:14px;font-weight:600;box-shadow:0 4px 16px rgba(0,0,0,.2);";
    tab.style.background = primary;
    tab.style[side === "left" ? "left" : "right"] = "100%";
    tab.style.borderRadius = side === "left" ? "0 12px 12px 0" : "12px 0 0 12px";
    var tabGlyph = document.createElement("span");
    tabGlyph.style.cssText = "display:flex;flex:none;";
    tabGlyph.innerHTML = ICON;
    tab.appendChild(tabGlyph);
    parts.glyph = tabGlyph;
    if (config.launcher_label) {
      var label = document.createElement("span");
      label.textContent = config.launcher_label;
      label.style.writingMode = "vertical-rl";
      tab.appendChild(label);
    }
    drawer.appendChild(tab);

    parts.root = drawer;
    parts.button = tab;
    parts.frame = frame;
    parts.kind = "panel";
    tab.addEventListener("click", function () { setOpen(!open); });
  }

  function layout() {
    var frame = parts.frame;
    if (!frame) return;
    var full = !wide.matches;
    if (parts.kind === "bubble") {
      parts.glyph.innerHTML = open ? CLOSE_ICON : ICON;
      if (open && full) {
        frame.style.cssText += "position:fixed;top:0;left:0;right:0;bottom:0;width:100vw;height:100%;border-radius:0;box-shadow:none;";
        frame.style[side === "left" ? "right" : "left"] = "0";
        parts.button.style.display = "none";
      } else {
        frame.style.position = "absolute";
        frame.style.top = "auto";
        frame.style.bottom = "72px";
        frame.style.left = side === "left" ? "0" : "auto";
        frame.style.right = side === "right" ? "0" : "auto";
        frame.style.width = "min(380px, calc(100vw - 32px))";
        frame.style.height = "min(560px, calc(100vh - 120px))";
        frame.style.borderRadius = "16px";
        frame.style.boxShadow = "0 16px 40px rgba(0,0,0,.24)";
        parts.button.style.display = "flex";
      }
    } else if (parts.kind === "panel") {
      var closed = side === "left" ? "translateX(-100%)" : "translateX(100%)";
      parts.glyph.innerHTML = open ? CHEVRON[side] : ICON;
      parts.root.style.width = full ? "100vw" : "min(400px, 100vw)";
      parts.root.style.transform = open ? "none" : closed;
      parts.button.style.display = open && full ? "none" : "flex";
    }
  }

  function autoOpen(config) {
    if (!config.auto_open || !parts.frame) return;
    var autoKey = "widget-auto:" + key;
    if (remembered(autoKey)) return;
    var seconds = Number(config.auto_open_delay);
    setTimeout(function () {
      if (open || remembered(autoKey)) return;
      remember(autoKey);
      setOpen(true);
    }, (isFinite(seconds) && seconds >= 0 ? seconds : 5) * 1000);
  }

  function start(config) {
    var branding = config.branding || {};
    if ((branding.colors || {}).primary) primary = branding.colors.primary;
    side = branding.position === "left" ? "left" : "right";
    var mode = MODES.indexOf(modeAttribute) >= 0 ? modeAttribute : (MODES.indexOf(config.display_mode) >= 0 ? config.display_mode : "bubble");
    if (mode === "inline") {
      var target = targetSelector ? document.querySelector(targetSelector) : null;
      if (target) startInline(target);
      return;
    }
    if (mode === "panel") startPanel(config);
    else startBubble(config);
    layout();
    autoOpen(config);
  }

  function begin(config) {
    if (document.body) start(config);
    else document.addEventListener("DOMContentLoaded", function () { start(config); });
  }

  fetch(origin + "/public/widgets/" + encodeURIComponent(key) + "/config")
    .then(function (response) { return response.json(); })
    .then(begin)
    .catch(function () { begin({}); });

  if (wide.addEventListener) wide.addEventListener("change", layout);
  else if (wide.addListener) wide.addListener(layout);

  window.addEventListener("message", function (event) {
    if (event.origin !== origin) return;
    if (!event.data || event.data.type !== "widget-close") return;
    if (parts.frame) setOpen(false);
  });
})();
