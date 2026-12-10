/* PayGate console core: router, auth, polling, DOM and formatting helpers.
   The admin key lives only in the `adminKey` closure variable below. */
(function () {
  "use strict";

  var adminKey = null;
  // Sentinel for a cookie-backed demo session; never sent anywhere, compared by identity.
  var DEMO_SESSION = {};
  var pages = {};
  var current = null; // {page, root}
  var pollers = [];
  var gateMessage = "";
  var GATE_DEFAULT = "Enter the admin key to connect. It stays in this tab's memory only.";
  var GATE_REJECTED = "The admin key was rejected. Enter the admin key to connect.";

  var $ = function (id) { return document.getElementById(id); };

  /* ---------- DOM helpers ---------- */

  function el(tag, opts, children) {
    var node = document.createElement(tag);
    opts = opts || {};
    if (opts["class"]) node.className = opts["class"];
    if (opts.text !== undefined && opts.text !== null) node.textContent = String(opts.text);
    if (opts.title) node.title = opts.title;
    if (opts.href) node.setAttribute("href", opts.href);
    if (opts.attrs) {
      Object.keys(opts.attrs).forEach(function (k) {
        var v = opts.attrs[k];
        if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? "" : String(v));
      });
    }
    if (opts.on) {
      Object.keys(opts.on).forEach(function (k) { node.addEventListener(k, opts.on[k]); });
    }
    if (children !== undefined && children !== null) {
      (Array.isArray(children) ? children : [children]).forEach(function (c) {
        if (c === null || c === undefined || c === false) return;
        node.appendChild(typeof c === "object" ? c : document.createTextNode(String(c)));
      });
    }
    return node;
  }

  function text(node, value) {
    var s = value === null || value === undefined ? "" : String(value);
    if (node.textContent !== s) node.textContent = s;
  }

  function markNew(node) {
    node.classList.add("is-new");
    node.addEventListener("animationend", function done() {
      node.classList.remove("is-new");
      node.removeEventListener("animationend", done);
    });
  }

  function reconcile(container, items, keyOf, create, update, emptyFactory) {
    var existing = {};
    var emptyNode = null;
    Array.prototype.slice.call(container.childNodes).forEach(function (n) {
      if (n.nodeType === 1 && n.getAttribute("data-empty") === "1") emptyNode = n;
      else if (n.nodeType === 1 && n.hasAttribute("data-key")) existing[n.getAttribute("data-key")] = n;
    });
    if (!items || items.length === 0) {
      Object.keys(existing).forEach(function (k) { container.removeChild(existing[k]); });
      if (!emptyNode && emptyFactory) {
        emptyNode = emptyFactory();
        if (emptyNode) {
          emptyNode.setAttribute("data-empty", "1");
          container.appendChild(emptyNode);
        }
      }
      return;
    }
    if (emptyNode) container.removeChild(emptyNode);
    var wanted = [];
    var seen = {};
    items.forEach(function (item) {
      var key = String(keyOf(item));
      if (seen[key]) return;
      seen[key] = true;
      var node = existing[key];
      if (!node) {
        node = create(item);
        node.setAttribute("data-key", key);
        // Only rows that arrive after the first render get the arrival highlight.
        if (container.hasAttribute("data-filled")) markNew(node);
      }
      update(node, item);
      wanted.push(node);
    });
    Object.keys(existing).forEach(function (k) {
      if (!seen[k]) container.removeChild(existing[k]);
    });
    container.setAttribute("data-filled", "1");
    var cursor = container.firstChild;
    wanted.forEach(function (node) {
      if (cursor === node) {
        cursor = cursor.nextSibling;
      } else {
        container.insertBefore(node, cursor);
      }
    });
  }

  /* ---------- formatting ---------- */

  function money(cents, currency) {
    var n = Math.trunc(Number(cents));
    if (!isFinite(n)) return "—";
    var neg = n < 0;
    var abs = Math.abs(n);
    var frac = String(abs % 100);
    if (frac.length < 2) frac = "0" + frac;
    var out = (neg ? "-" : "") + Math.floor(abs / 100) + "." + frac;
    return currency ? out + " " + currency : out;
  }

  function duration(seconds) {
    var s = Math.max(0, Math.floor(Number(seconds) || 0));
    var d = Math.floor(s / 86400);
    var h = Math.floor((s % 86400) / 3600);
    var m = Math.floor((s % 3600) / 60);
    var r = s % 60;
    if (d > 0) return d + "d " + h + "h";
    if (h > 0) return h + "h " + m + "m";
    if (m > 0) return m + "m " + r + "s";
    return r + "s";
  }

  function parseTime(iso) {
    if (!iso) return NaN;
    return new Date(iso).getTime();
  }

  function ago(iso) {
    var t = parseTime(iso);
    if (isNaN(t)) return "—";
    var s = Math.max(0, Math.floor((Date.now() - t) / 1000));
    if (s < 60) return s + "s ago";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
  }

  function datetime(iso) {
    var t = parseTime(iso);
    if (isNaN(t)) return "—";
    return new Date(t).toISOString().slice(0, 19).replace("T", " ") + "Z";
  }

  /* ---------- toast ---------- */

  function toast(message, kind) {
    var box = $("toasts");
    if (!box) return;
    var node = el("div", { "class": "toast " + (kind || "info"), text: message });
    box.appendChild(node);
    while (box.childNodes.length > 3) box.removeChild(box.firstChild);
    setTimeout(function () {
      if (node.parentNode) node.parentNode.removeChild(node);
    }, 3000);
  }

  function clearToasts() {
    var box = $("toasts");
    while (box && box.firstChild) box.removeChild(box.firstChild);
  }

  /* ---------- components ---------- */

  var SVG_NS = "http://www.w3.org/2000/svg";

  function svgIcon(cls, paths) {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "14");
    svg.setAttribute("height", "14");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    svg.setAttribute("class", cls);
    paths.forEach(function (d) {
      var path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    });
    return svg;
  }

  // An icon after the id, like most consoles: the id keeps its width and truncates before the
  // icon, so the control never covers the value. It flips to a check mark for a moment on copy.
  function copyButton(value) {
    var btn = el("button", {
      "class": "copy", title: "Copy", attrs: { type: "button", "aria-label": "Copy " + value }
    });
    btn.appendChild(svgIcon("ic-copy", ["M5.5 1.5h7a2 2 0 0 1 2 2v7", "M1.5 5.5a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-6a2 2 0 0 1-2-2z"]));
    btn.appendChild(svgIcon("ic-check", ["M3 8.5l3.2 3L13 4.5"]));
    btn.addEventListener("click", function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      var clip = navigator.clipboard;
      if (!clip || !clip.writeText) { toast("Copy is not available here", "error"); return; }
      clip.writeText(String(value)).then(
        function () {
          btn.classList.add("copied");
          btn.setAttribute("title", "Copied");
          toast("Copied " + value, "ok");
          setTimeout(function () { btn.classList.remove("copied"); btn.setAttribute("title", "Copy"); }, 1200);
        },
        function () { toast("Copy failed", "error"); }
      );
    });
    return btn;
  }

  function idCell(value, opts) {
    opts = opts || {};
    var v = value === null || value === undefined ? "" : String(value);
    var wrap = el("span", { "class": "id", title: v });
    if (opts.href) {
      wrap.appendChild(el("a", { "class": "idtext mono", text: v, href: opts.href, attrs: { "data-link": true } }));
    } else {
      wrap.appendChild(el("span", { "class": "idtext mono", text: v }));
    }
    if (opts.copy !== false && v) wrap.appendChild(copyButton(v));
    return wrap;
  }

  function pill(state) {
    return el("span", { "class": "pill " + state, text: String(state).replace(/_/g, " ") });
  }

  function chip(label) {
    return el("span", { "class": "chip", text: label });
  }

  function verdict(result, tampered) {
    result = result || {};
    var node;
    if (result.valid) {
      node = el("span", { "class": "verdict ok", text: "✓ valid" });
    } else {
      var msg = "✗ " + (result.reason || "invalid");
      if (result.field) msg += " · " + result.field;
      node = el("span", { "class": "verdict bad", text: msg });
    }
    if (tampered) node.title = "Tampered copy";
    return node;
  }

  function table(spec) {
    var cols = (spec && spec.columns) || [];
    var t = el("table", { "class": "data" });
    var group = el("colgroup");
    var headRow = el("tr");
    var hideIdx = [];
    cols.forEach(function (c, i) {
      if (c.narrowHide) hideIdx.push("nh-" + (i + 1));
      if (!c.label) throw new Error("table column needs a label");
      var colCls = [c.cls, c.narrowHide ? "narrowHide" : ""].filter(Boolean).join(" ");
      group.appendChild(el("col", colCls ? { "class": colCls } : {}));
      var thCls = [c.align === "right" ? "num" : "", c.narrowHide ? "narrowHide" : ""].filter(Boolean).join(" ");
      headRow.appendChild(el("th", { "class": thCls, text: c.label, attrs: { scope: "col" } }));
    });
    if (hideIdx.length) t.className = "data " + hideIdx.join(" ");
    var tbody = el("tbody");
    t.appendChild(group);
    t.appendChild(el("thead", {}, headRow));
    t.appendChild(tbody);
    return { table: t, tbody: tbody };
  }

  // Give each table a visually-hidden caption taken from its panel's title.
  function captionTables(root) {
    Array.prototype.forEach.call(root.querySelectorAll("section.panel"), function (sec) {
      var h = sec.querySelector("h2");
      Array.prototype.forEach.call(sec.querySelectorAll("table"), function (t) {
        if (t.querySelector("caption") || !h) return;
        t.insertBefore(el("caption", { "class": "sr-only", text: h.textContent }), t.firstChild);
      });
    });
  }

  function announce(message) {
    var a = $("announcer");
    if (!a) return;
    a.textContent = "";
    setTimeout(function () { a.textContent = message; }, 50);
  }

  function focusHeading() {
    var view = $("view");
    var h = view && view.querySelector("h1, h2");
    if (!h) h = view;
    if (!h) return;
    if (!h.hasAttribute("tabindex")) h.setAttribute("tabindex", "-1");
    h.focus({ preventScroll: true });
    announce(document.title);
  }

  function panel(title, opts) {
    opts = opts || {};
    var head = el("div", { "class": "panel-head" }, el("h2", { text: title }));
    var countNode = null;
    if (opts.count) {
      countNode = el("span", { "class": "count", text: "0" });
      head.appendChild(countNode);
    }
    if (opts.actions && opts.actions.length) {
      head.appendChild(el("div", { "class": "actions" }, opts.actions));
    }
    var body = el("div", { "class": "panel-body" });
    var section = el("section", { "class": "panel" }, [head, body]);
    return {
      section: section,
      body: body,
      setCount: function (n) { if (countNode) text(countNode, n); }
    };
  }

  function approver() {
    var input = $("approver");
    var v = input && input.value ? input.value.trim() : "";
    return v || "operator";
  }

  /* ---------- dot ---------- */

  function setDot(kind, title) {
    var st = $("status-text");
    if (!st) return;
    var t = title || (kind === "on" ? "Connected" : kind === "error" ? "Error" : "Not connected");
    if (kind === "on") t += " \u00b7 live";
    if (st.textContent !== t) text(st, t);
    st.dataset.state = kind;
  }

  /* ---------- network ---------- */

  function request(key, method, path, body) {
    var headers = { Accept: "application/json" };
    // A demo session authenticates with the server's HttpOnly cookie, never a key in JS.
    var demo = key === DEMO_SESSION;
    if (!demo) headers.Authorization = "Bearer " + key;
    var init = { method: method, headers: headers, cache: "no-store", credentials: demo ? "same-origin" : "omit" };
    if (body !== undefined && body !== null) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    return fetch(path, init).then(function (res) {
      return res.text().then(function (raw) {
        var data = null;
        if (raw) {
          try { data = JSON.parse(raw); } catch (e) { data = raw; }
        }
        return { status: res.status, data: data };
      });
    });
  }

  function api(method, path, body) {
    if (!adminKey) return Promise.reject(new Error("not_connected"));
    return request(adminKey, method, path, body).then(function (r) {
      if (r.status === 401) {
        disconnect("rejected");
        throw new Error("unauthorized");
      }
      return r;
    });
  }

  function apiAs(key, method, path, body) {
    return request(key, method, path, body);
  }

  /* ---------- pollers ---------- */

  var SLOW_MS = 10000;
  var FAST_MS = 2000;
  var STALE_AFTER = 30000;

  function viewSig() {
    var v = document.getElementById("view");
    var s = v ? v.textContent : "";
    var h = s.length;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
    return h;
  }

  function poll(fn, ms) {
    var base = ms || FAST_MS;
    var p = { alive: true, timer: null, running: false, sig: null, since: Date.now() };
    pollers.push(p);
    function schedule() {
      clearTimeout(p.timer);
      if (!p.alive || document.visibilityState === "hidden") return;
      var slow = Date.now() - p.since >= STALE_AFTER;
      p.timer = setTimeout(tick, slow ? Math.max(SLOW_MS, base) : base);
    }
    p.reset = function () { p.since = Date.now(); };
    p.resume = function () { clearTimeout(p.timer); if (p.alive && !p.running) tick(); };
    function tick() {
      if (!p.alive || p.running || document.visibilityState === "hidden") return;
      p.running = true;
      var result;
      try { result = Promise.resolve(fn()); } catch (e) { result = Promise.reject(e); }
      result.then(
        function () {
          if (!p.alive) return;
          if (adminKey) setDot("on");
          // Cheap signature: hash of the rendered view text after the fetch applied.
          var s = viewSig();
          if (s !== p.sig) { p.sig = s; p.since = Date.now(); }
        },
        function (e) {
          if (p.alive && adminKey) setDot("error", e && e.message ? e.message : "Error");
        }
      ).then(function () {
        p.running = false;
        schedule();
      });
    }
    tick();
    return function stop() {
      p.alive = false;
      clearTimeout(p.timer);
    };
  }

  function stopPollers() {
    pollers.forEach(function (p) { p.alive = false; clearTimeout(p.timer); });
    pollers = [];
  }

  /* ---------- router ---------- */

  function registerPage(name, page) {
    pages[name] = page;
    page.name = name;
  }

  function unmountCurrent() {
    if (!current) return;
    var c = current;
    current = null;
    try { if (c.page.unmount) c.page.unmount(); } catch (e) { /* page cleanup must not block routing */ }
  }

  function updateNav() {
    var path = location.pathname.replace(/\/+$/, "") || "/ui";
    var links = document.querySelectorAll("#nav a");
    Array.prototype.forEach.call(links, function (a) {
      var href = a.getAttribute("href");
      var active = href === "/ui"
        ? path !== "/ui/policies" && path !== "/ui/agents"
        : path === href;
      if (active) { a.classList.add("active"); a.setAttribute("aria-current", "page"); }
      else { a.classList.remove("active"); a.removeAttribute("aria-current"); }
    });
  }

  function route() {
    var view = $("view");
    stopPollers();
    unmountCurrent();
    view.replaceChildren();
    updateNav();
    if (!adminKey) {
      document.title = "PayGate operator";
      view.appendChild(el("p", { attrs: { id: "gate" }, text: gateMessage || GATE_DEFAULT }));
      announce(document.title);
      return;
    }
    var path = location.pathname;
    var names = Object.keys(pages);
    for (var i = 0; i < names.length; i++) {
      var page = pages[names[i]];
      var m = page.pattern.exec(path);
      if (!m) continue;
      document.title = (page.title || "PayGate") + " · PayGate";
      var root = el("div", { "class": "page page-" + names[i] });
      view.appendChild(root);
      current = { page: page, root: root };
      try {
        page.mount(root, m.slice(1).map(decodeParam));
      } catch (e) {
        var p = panel("Something went wrong");
        p.body.appendChild(el("p", { "class": "muted", text: e && e.message ? e.message : "The page failed to load." }));
        root.replaceChildren(p.section);
      }
      captionTables(view);
      focusHeading();
      setTimeout(function () { captionTables(view); }, 400);
      return;
    }
    document.title = "Not found · PayGate";
    var nf = panel("Not found");
    nf.body.appendChild(el("p", { "class": "muted", text: "There is no page at this address. " }, [
      el("a", { href: "/ui", text: "Back to the console", attrs: { "data-link": true } })
    ]));
    view.appendChild(nf.section);
    focusHeading();
  }

  function decodeParam(s) {
    try { return decodeURIComponent(s); } catch (e) { return s; }
  }

  function navigate(path) {
    if (location.pathname + location.search !== path) history.pushState(null, "", path);
    route();
    window.scrollTo(0, 0);
  }

  /* ---------- connect / disconnect ---------- */

  function renderConnect() {
    var form = $("connect");
    if (!form || adminKey === DEMO_SESSION) return;
    var input = $("key");
    var btn = form.querySelector("button");
    if (adminKey) {
      input.hidden = true;
      text(btn, "Disconnect");
    } else {
      input.hidden = false;
      text(btn, "Connect");
    }
  }

  function disconnect(reason) {
    var wasConnected = adminKey !== null;
    // A dead demo session falls back to the key gate, so the form has to come back.
    if (adminKey === DEMO_SESSION) restoreConnectForm();
    clearToasts();
    adminKey = null;
    stopPollers();
    unmountCurrent();
    if (reason === "rejected") {
      gateMessage = GATE_REJECTED;
      setDot("error", "Admin key rejected");
      if (wasConnected) toast("Admin key rejected", "error");
    } else {
      gateMessage = GATE_DEFAULT;
      setDot("off");
    }
    renderConnect();
    route();
  }

  function connect(candidate) {
    var key = (candidate || "").trim();
    if (!key) {
      gateMessage = GATE_DEFAULT;
      toast("Enter the admin key first", "error");
      return Promise.resolve();
    }
    return request(key, "GET", "/v1/admin/agents").then(function (r) {
      if (r.status === 401 || r.status === 403) {
        gateMessage = GATE_REJECTED;
        setDot("error", "Admin key rejected");
        toast("Admin key rejected", "error");
        route();
        return;
      }
      if (r.status >= 400) {
        setDot("error", "Server error");
        toast("Could not connect (HTTP " + r.status + ")", "error");
        return;
      }
      clearToasts();
      adminKey = key;
      gateMessage = "";
      setDot("on");
      renderConnect();
      toast("Connected", "ok");
      route();
    }, function () {
      setDot("error", "Cannot reach server");
      toast("Could not reach the server", "error");
    });
  }

  /* ---------- demo session ---------- */

  var connectSlot = null;

  function removeConnectForm() {
    var form = $("connect");
    if (!form || !form.parentNode) return;
    connectSlot = { parent: form.parentNode, next: form.nextSibling, form: form };
    form.parentNode.removeChild(form);
  }

  function restoreConnectForm() {
    if (!connectSlot || $("connect")) return;
    connectSlot.parent.insertBefore(connectSlot.form, connectSlot.next);
    connectSlot = null;
  }

  // One probe with no Authorization header: 200 means the server issued a demo session
  // cookie, so the console opens with no key prompt. Anything else keeps the key gate.
  function tryDemoSession() {
    return request(DEMO_SESSION, "GET", "/v1/admin/agents").then(function (r) {
      if (r.status !== 200) return false;
      adminKey = DEMO_SESSION;
      gateMessage = "";
      removeConnectForm();
      setDot("on", "Demo session");
      return true;
    }, function () { return false; });
  }

  /* ---------- boot ---------- */

  function setupTheme() {
    var btn = $("theme-toggle");
    if (!btn) return;
    function paint() {
      var dark = document.documentElement.dataset.theme === "dark";
      btn.setAttribute("aria-pressed", dark ? "true" : "false");
      text(btn, dark ? "Light" : "Dark");
    }
    btn.addEventListener("click", function () {
      var next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("paygate-theme", next); } catch (e) { /* ignore */ }
      paint();
    });
    paint();
  }

  function start() {
    setupTheme();
    var form = $("connect");
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var input = $("key");
      if (adminKey) {
        disconnect("manual");
        return;
      }
      var value = input.value;
      input.value = "";
      connect(value);
    });
    document.addEventListener("click", function (ev) {
      if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
      var a = ev.target && ev.target.closest ? ev.target.closest("a[data-link]") : null;
      if (!a) return;
      var target = a.getAttribute("target");
      if (target && target !== "_self") return;
      var href = a.getAttribute("href");
      if (!href || href.charAt(0) !== "/") return;
      ev.preventDefault();
      navigate(href);
    });
    window.addEventListener("popstate", route);
    function wake() { pollers.forEach(function (p) { if (p.alive) p.reset(); }); }
    document.addEventListener("click", wake, true);
    document.addEventListener("keydown", wake, true);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "hidden") return;
      pollers.forEach(function (p) { if (p.alive) { p.reset(); p.resume(); } });
    });
    renderConnect();
    setDot("off");
    tryDemoSession().then(function () { route(); });
  }

  window.PG = {
    registerPage: registerPage,
    navigate: navigate,
    api: api,
    apiAs: apiAs,
    poll: poll,
    disconnect: disconnect,
    el: el,
    text: text,
    reconcile: reconcile,
    money: money,
    duration: duration,
    ago: ago,
    datetime: datetime,
    idCell: idCell,
    copyButton: copyButton,
    pill: pill,
    chip: chip,
    verdict: verdict,
    toast: toast,
    table: table,
    panel: panel,
    approver: approver
  };

  document.addEventListener("DOMContentLoaded", start);
})();
