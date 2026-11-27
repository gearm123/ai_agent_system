(function () {
  var script = document.currentScript;
  if (!script) return;
  var key = script.getAttribute("data-key") || "";
  if (!key) return;
  var identity = script.getAttribute("data-identity") || "";
  var context = script.getAttribute("data-context") || "";
  var source = script.src || "";
  var origin = source.slice(0, source.indexOf("/widget.js"));
  if (!origin) return;

  var root = document.createElement("div");
  root.style.position = "fixed";
  root.style.zIndex = "2147483000";
  root.style.bottom = "20px";
  root.style.right = "20px";
  document.body.appendChild(root);

  var button = document.createElement("button");
  button.type = "button";
  button.setAttribute("aria-label", "Chat");
  button.textContent = "Chat";
  button.style.width = "60px";
  button.style.height = "60px";
  button.style.border = "0";
  button.style.borderRadius = "50%";
  button.style.background = "#1f6b4a";
  button.style.color = "#fff";
  button.style.cursor = "pointer";
  button.style.boxShadow = "0 8px 24px rgba(0,0,0,.2)";
  root.appendChild(button);

  var panel = document.createElement("iframe");
  panel.title = "Chat";
  panel.style.display = "none";
  panel.style.position = "absolute";
  panel.style.bottom = "72px";
  panel.style.right = "0";
  panel.style.width = "min(380px, calc(100vw - 32px))";
  panel.style.height = "min(560px, calc(100vh - 120px))";
  panel.style.border = "0";
  panel.style.borderRadius = "16px";
  panel.style.background = "#fff";
  panel.style.boxShadow = "0 16px 40px rgba(0,0,0,.24)";
  root.appendChild(panel);

  function place(side) {
    var edge = side === "left" ? "left" : "right";
    var other = edge === "left" ? "right" : "left";
    root.style.left = edge === "left" ? "20px" : "auto";
    root.style.right = edge === "right" ? "20px" : "auto";
    panel.style.left = edge === "left" ? "0" : "auto";
    panel.style.right = edge === "right" ? "0" : "auto";
    panel.style[other] = "auto";
  }

  fetch(origin + "/public/widgets/" + encodeURIComponent(key) + "/config")
    .then(function (response) { return response.json(); })
    .then(function (config) {
      var branding = config.branding || {};
      var colors = branding.colors || {};
      if (colors.primary) button.style.background = colors.primary;
      if (branding.name) button.setAttribute("aria-label", branding.name);
      place(branding.position);
    })
    .catch(function () { place("right"); });

  var open = false;
  button.addEventListener("click", function () {
    open = !open;
    if (open && !panel.src) {
      var query = new URLSearchParams();
      query.set("mode", "bubble");
      if (identity) query.set("identity", identity);
      if (context) query.set("context", context);
      panel.src = origin + "/c/" + encodeURIComponent(key) + "?" + query.toString();
    }
    panel.style.display = open ? "block" : "none";
  });

  window.addEventListener("message", function (event) {
    if (event.origin !== origin) return;
    if (!event.data || event.data.type !== "widget-close") return;
    open = false;
    panel.style.display = "none";
  });
})();
