(function () {
  "use strict";

  var PG = window.PG;

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function chipList(list) {
    var wrap = PG.el("span", { class: "chips" });
    (list || []).forEach(function (t) { wrap.appendChild(PG.chip(t)); });
    if (!(list || []).length) wrap.textContent = "—";
    return wrap;
  }

  function emptyRow(text, span) {
    var tr = PG.el("tr");
    tr.appendChild(PG.el("td", { text: text, attrs: { colspan: String(span) } }));
    return tr;
  }

  function cells(tr, n, classes) {
    tr._c = [];
    for (var i = 0; i < n; i++) {
      var td = PG.el("td", { class: classes[i] || "" });
      tr._c.push(td);
      tr.appendChild(td);
    }
  }

  function humanWindow(sec) {
    if (sec % 86400 === 0 && sec >= 86400 * 2) return (sec / 86400) + "d";
    if (sec % 3600 === 0) return (sec / 3600) + "h";
    if (sec % 60 === 0) return (sec / 60) + "m";
    return sec + "s";
  }

  function setSig(td, sig, factory) {
    if (td._sig === sig) return;
    td._sig = sig;
    clear(td);
    td.appendChild(factory());
  }

  function makePoller(root, build) {
    var alive = true;
    var busy = false;
    function tick() {
      if (!alive || busy) return Promise.resolve();
      busy = true;
      return build().catch(function () { /* transient */ }).then(function () { busy = false; });
    }
    tick();
    PG.poll(tick, 2000);
    return function () { alive = false; };
  }

  // ---------------------------------------------------------------- policies
  var stopPolicies = null;

  PG.registerPage("policies", {
    pattern: /^\/ui\/policies$/,
    title: "Policies",
    mount: function (root) {
      clear(root);
      var panel = PG.panel("Policies", { count: true });
      var t = PG.table({ columns: [
        { label: "Name", cls: "c-pol-name" },
        { label: "Id", cls: "c-pol-id", narrowHide: true },
        { label: "Caps", cls: "c-pol-caps" },
        { label: "Approval at", cls: "c-pol-approval", align: "right", narrowHide: true },
        { label: "Risk ceiling", cls: "c-pol-risk", narrowHide: true },
        { label: "Endpoints", cls: "c-pol-endpoints", narrowHide: true },
        { label: "Payees", cls: "c-pol-payees", narrowHide: true },
        { label: "Enabled", cls: "c-pol-enabled" }
      ] });
      t.table.classList.add("wrap-rows");
      panel.body.appendChild(t.table);
      root.appendChild(panel.section);

      function create() {
        var tr = PG.el("tr");
        cells(tr, 8, ["", "", "", "num", "", "", "", ""]);
        return tr;
      }
      function update(tr, p) {
        var c = tr._c;
        var cur = p.currency || "USD";
        PG.text(c[0], p.name);
        setSig(c[1], p.id, function () { return PG.idCell(p.id); });
        var capsSig = [p.max_amount_cents, p.window_cap_cents, p.window_seconds, cur].join("|");
        setSig(c[2], capsSig, function () {
          var box = PG.el("div", { class: "lines" });
          box.appendChild(PG.el("div", { text: PG.money(p.max_amount_cents, cur) + " per action" }));
          box.appendChild(PG.el("div", { text: PG.money(p.window_cap_cents, cur) + " per " + humanWindow(p.window_seconds) }));
          return box;
        });
        PG.text(c[3], PG.money(p.require_approval_above_cents, cur));
        PG.text(c[4], p.max_risk_tier);
        var eps = (p.endpoint_allowlist || []);
        setSig(c[5], eps.join("|"), function () { return chipList(eps); });
        var pys = (p.payee_allowlist || []);
        setSig(c[6], pys.join("|"), function () { return chipList(pys); });
        var en = !!p.enabled;
        setSig(c[7], String(en), function () {
          return PG.el("span", { class: "pill " + (en ? "ok" : "expired"), text: en ? "Enabled" : "Disabled" });
        });
      }

      stopPolicies = makePoller(root, function () {
        return PG.api("GET", "/v1/admin/policies").then(function (r) {
          if (r.status !== 200) return;
          var list = (r.data && r.data.policies) || [];
          PG.reconcile(t.tbody, list, function (p) { return p.id; }, create, update,
            function () { return emptyRow("No policies yet.", 8); });
          panel.setCount(list.length);
        });
      });
    },
    unmount: function () {
      if (stopPolicies) stopPolicies();
      stopPolicies = null;
    }
  });

  // ------------------------------------------------------------------ agents
  var stopAgents = null;

  PG.registerPage("agents", {
    pattern: /^\/ui\/agents$/,
    title: "Agents",
    mount: function (root) {
      clear(root);
      var panel = PG.panel("Agents", { count: true });
      var t = PG.table({ columns: [
        { label: "Name", cls: "c-agt-name" },
        { label: "Id", cls: "c-agt-id", narrowHide: true },
        { label: "Key", cls: "c-agt-key", narrowHide: true },
        { label: "Status", cls: "c-agt-status" },
        { label: "Created", cls: "c-agt-created", narrowHide: true },
        { label: "Last action", cls: "c-agt-last", narrowHide: true },
        { label: "Toggle", cls: "c-agt-toggle" }
      ] });
      panel.body.appendChild(t.table);
      root.appendChild(panel.section);
      var alive = true;
      var refreshNow = null;

      function toggle(agent, btn) {
        var verb = agent.status === "active" ? "disable" : "enable";
        btn.disabled = true;
        PG.api("POST", "/v1/admin/agents/" + encodeURIComponent(agent.id) + "/" + verb).then(function (r) {
          if (r.status === 200) {
            PG.toast("Agent " + agent.name + (verb === "disable" ? " disabled" : " enabled"), "ok");
          } else {
            PG.toast("Could not " + verb + " agent (status " + r.status + ")", "error");
          }
          if (alive && refreshNow) return refreshNow();
        }).catch(function () {
          PG.toast("Could not " + verb + " agent", "error");
        }).then(function () { btn.disabled = false; });
      }

      function create() {
        var tr = PG.el("tr");
        cells(tr, 7, ["", "", "mono", "", "mono", "", ""]);
        tr._btn = PG.el("button", { class: "btn small", attrs: { type: "button" } });
        tr._btn.addEventListener("click", function () { toggle(tr._agent, tr._btn); });
        tr._c[6].appendChild(tr._btn);
        return tr;
      }
      function update(tr, a) {
        var c = tr._c;
        tr._agent = a;
        PG.text(c[0], a.name);
        setSig(c[1], a.id, function () { return PG.idCell(a.id); });
        var key = "pgk_" + "live_" + (a.key_prefix_hex || "") + "…";
        PG.text(c[2], key);
        setSig(c[3], a.status, function () {
          return PG.el("span", { class: "pill " + (a.status === "active" ? "ok" : "expired"), text: a.status });
        });
        PG.text(c[4], a.created_at ? PG.datetime(a.created_at) : "—");
        PG.text(c[5], a.last_action_at ? PG.ago(a.last_action_at) : "never");
        PG.text(tr._btn, a.status === "active" ? "Disable" : "Enable");
        tr._btn.setAttribute("aria-label", (a.status === "active" ? "Disable agent " : "Enable agent ") + a.name + " " + a.id);
      }

      function fetchAgents() {
        return PG.api("GET", "/v1/admin/agents").then(function (r) {
          if (r.status !== 200 || !alive) return;
          var list = (r.data && r.data.agents) || (Array.isArray(r.data) ? r.data : []);
          PG.reconcile(t.tbody, list, function (a) { return a.id; }, create, update,
            function () { return emptyRow("No agents yet.", 7); });
          panel.setCount(list.length);
        });
      }
      refreshNow = fetchAgents;

      var stop = makePoller(root, fetchAgents);
      stopAgents = function () { alive = false; stop(); };
    },
    unmount: function () {
      if (stopAgents) stopAgents();
      stopAgents = null;
    }
  });
})();
