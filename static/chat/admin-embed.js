(function () {
  var script = document.currentScript;
  if (!script) return;
  var origin = new URL(script.src).origin;
  var tokenUrl = script.getAttribute("data-token-url");
  if (!tokenUrl) return;
  var side = script.getAttribute("data-position") === "left" ? "left" : "right";

  var style = document.createElement("style");
  style.textContent =
    ".bsx-btn{position:fixed;bottom:20px;" + side + ":20px;z-index:2147483000;padding:10px 16px;border:0;border-radius:999px;background:#1f4fd8;color:#fff;font:600 14px system-ui,sans-serif;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.25)}" +
    ".bsx-panel{position:fixed;top:0;bottom:0;" + side + ":0;width:420px;max-width:100vw;z-index:2147483001;background:#fff;box-shadow:0 0 24px rgba(0,0,0,.3);display:none;flex-direction:column}" +
    ".bsx-panel.open{display:flex}" +
    ".bsx-bar{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;border-bottom:1px solid #ddd;font:600 14px system-ui,sans-serif;color:#222}" +
    ".bsx-close{border:0;background:none;font-size:22px;line-height:1;cursor:pointer;color:#222}" +
    ".bsx-body{flex:1;position:relative}" +
    ".bsx-body iframe{position:absolute;inset:0;width:100%;height:100%;border:0}" +
    ".bsx-msg{padding:16px;font:14px system-ui,sans-serif;color:#b00020}" +
    "@media(max-width:480px){.bsx-panel{width:100vw;height:100vh}}";
  document.head.appendChild(style);

  var button = document.createElement("button");
  button.type = "button";
  button.className = "bsx-btn";
  button.textContent = "AI assistant";

  var panel = document.createElement("div");
  panel.className = "bsx-panel";
  var bar = document.createElement("div");
  bar.className = "bsx-bar";
  var title = document.createElement("span");
  title.textContent = "AI assistant";
  var close = document.createElement("button");
  close.type = "button";
  close.className = "bsx-close";
  close.setAttribute("aria-label", "Close");
  close.textContent = "×";
  var body = document.createElement("div");
  body.className = "bsx-body";
  bar.appendChild(title);
  bar.appendChild(close);
  panel.appendChild(bar);
  panel.appendChild(body);

  function show(message) {
    body.innerHTML = "";
    var note = document.createElement("div");
    note.className = "bsx-msg";
    note.textContent = message;
    body.appendChild(note);
  }

  function open() {
    panel.classList.add("open");
    button.style.display = "none";
    body.innerHTML = "";
    fetch(tokenUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) throw new Error("status " + response.status);
        return response.json();
      })
      .then(function (data) {
        if (!data || !data.token) throw new Error("no token");
        if (!panel.classList.contains("open")) return;
        var frame = document.createElement("iframe");
        frame.title = "AI assistant";
        frame.src = origin + "/app/embed/chat?token=" + encodeURIComponent(data.token);
        body.innerHTML = "";
        body.appendChild(frame);
      })
      .catch(function () {
        show("The assistant could not sign you in. Please reload the page and try again.");
      });
  }

  function shut() {
    panel.classList.remove("open");
    button.style.display = "";
    body.innerHTML = "";
  }

  button.addEventListener("click", open);
  close.addEventListener("click", shut);
  document.body.appendChild(button);
  document.body.appendChild(panel);
})();
