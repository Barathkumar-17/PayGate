(function () {
  "use strict";

  var PG = window.PG;
  var TERMINAL = { denied: 1, executed: 1, failed: 1, expired: 1 };
  var RULES = [
    { name: "policy_present", code: "no_policy" },
    { name: "currency_supported", code: "currency_not_supported" },
    { name: "endpoint_allowlist", code: "endpoint_not_allowed" },
    { name: "payee_allowlist", code: "payee_not_allowed" },
    { name: "per_action_cap", code: "amount_cap_exceeded" },
    { name: "risk_tier_ceiling", code: "risk_tier_blocked" },
    { name: "rolling_window_cap", code: "window_cap_exceeded" },
    { name: "require_approval_threshold", code: "requires_approval" },
    { name: "high_risk_tier", code: "high_risk_tier" },
    { name: "allow", code: "ok" }
  ];
  var RESULT = {
    pass: { label: "Pass", cls: "ok" },
    fail: { label: "Fail", cls: "denied" },
    flagged: { label: "Flagged", cls: "awaiting_approval" },
    skipped: { label: "Not evaluated", cls: "expired" },
    na: { label: "Not applicable", cls: "expired" }
  };

  function idFromPath(params) {
    var parts = String(window.location.pathname || "").split("/");
    var last = parts[parts.length - 1] || "";
    if (!last && params) {
      last = Array.isArray(params) ? String(params[params.length - 1] || "") : String(params[1] || params[0] || "");
    }
    try { return decodeURIComponent(last); } catch (e) { return last; }
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function backLink(href, label) {
    return PG.el("a", { class: "back", href: href, text: label, attrs: { "data-link": "" } });
  }

  function notFound(root, what, backHref, backLabel) {
    clear(root);
    var p = PG.panel("Not found");
    p.body.appendChild(PG.el("p", { text: "No " + what + " with this id exists, or it is not visible to the admin key." }));
    p.body.appendChild(backLink(backHref, backLabel));
    root.appendChild(p.section);
  }

  // Two-column key/value table whose cells update in place.
  function makeKV(labels) {
    var table = PG.el("table", { class: "kv" });
    var tbody = PG.el("tbody");
    table.appendChild(tbody);
    var cells = {};
    labels.forEach(function (label) {
      var tr = PG.el("tr");
      var th = PG.el("th", { text: label, attrs: { scope: "row" } });
      var td = PG.el("td");
      tr.appendChild(th);
      tr.appendChild(td);
      tbody.appendChild(tr);
      cells[label] = td;
    });
    return {
      table: table,
      set: function (label, value, mono) {
        var td = cells[label];
        var sig = "t:" + (mono ? "m:" : "") + value;
        if (td._sig === sig) return;
        td._sig = sig;
        clear(td);
        var empty = value == null || value === "";
        td.className = mono && !empty ? "mono" : "";
        td.textContent = empty ? "—" : String(value);
      },
      setNode: function (label, sig, factory) {
        var td = cells[label];
        sig = "n:" + sig;
        if (td._sig === sig) return;
        td._sig = sig;
        clear(td);
        td.className = "";
        var n = factory();
        if (n) td.appendChild(n);
      }
    };
  }

  function chips(list) {
    var wrap = PG.el("span", { class: "chips" });
    (list || []).forEach(function (t) { wrap.appendChild(PG.chip(t)); });
    if (!(list || []).length) wrap.textContent = "—";
    return wrap;
  }

  function deriveTrace(a, reasons) {
    var d = a.decision || {};
    var idx = -1;
    var i;
    for (i = 0; i < RULES.length; i++) {
      if (RULES[i].name === d.rule) { idx = i; break; }
    }
    if (idx < 0) {
      for (i = 0; i < RULES.length; i++) {
        if (RULES[i].code === d.reason_code) { idx = i; break; }
      }
    }
    var out = [];
    var mode;
    if (d.allowed === false && idx >= 0 && idx <= 6) mode = "deny";
    else if (idx === 7 || idx === 8 || a.approval) mode = "approval";
    else if (d.allowed) mode = "allow";
    else mode = "deny";
    for (i = 0; i < RULES.length; i++) {
      var r = "skipped";
      if (mode === "deny") {
        if (idx < 0) r = "skipped";
        else if (i < idx) r = "pass";
        else if (i === idx) r = "fail";
      } else if (mode === "approval") {
        if (i <= 6) r = "pass";
        else if (i === 9) r = "na";
        else {
          var hit = (reasons || []).some(function (x) { return x === RULES[i].name || x === RULES[i].code; });
          r = hit ? "flagged" : "pass";
        }
      } else {
        r = "pass";
      }
      out.push({ idx: i, name: RULES[i].name, code: RULES[i].code, result: r });
    }
    return out;
  }

  function resultPill(res) {
    var info = RESULT[res];
    return PG.el("span", { class: "pill " + info.cls, text: info.label });
  }

  // ------------------------------------------------------------ action page
  var actionPage = {
    timerStop: false,
    mount: function (root, params) {
      var id = idFromPath(params);
      var alive = true;
      var busy = false;
      var notFoundShown = false;
      var verified = {}; // receipt id -> verdict result
      var verifying = {};
      this._stop = function () { alive = false; };

      var head = PG.el("div", { class: "page-head" });
      var idWrap = PG.el("span", { class: "head-id" });
      idWrap.appendChild(PG.idCell(id));
      var pillHold = PG.el("span", { class: "head-pill" });
      var amountEl = PG.el("div", { class: "amount mono", text: "…" });
      head.appendChild(backLink("/ui", "← Console"));
      head.appendChild(idWrap);
      head.appendChild(pillHold);
      head.appendChild(amountEl);

      var reqPanel = PG.panel("Request");
      var req = makeKV(["Client action id", "Agent", "Endpoint", "Payee", "Amount", "Currency", "Risk tier", "Created"]);
      reqPanel.body.appendChild(req.table);

      var tracePanel = PG.panel("Policy trace");
      var traceTable = PG.table({ columns: [
        { label: "Step", cls: "w-step" },
        { label: "Rule", cls: "w-35" },
        { label: "Reason code", cls: "w-35", narrowHide: true },
        { label: "Result", cls: "w-22" }
      ] });
      var traceMsg = PG.el("p", { class: "muted" });
      tracePanel.body.appendChild(traceTable.table);
      tracePanel.body.appendChild(traceMsg);

      var apPanel = PG.panel("Approval");
      var ap = makeKV(["Status", "Reasons", "Expires", "Decided by", "Decided at", "Decision note"]);
      var apNone = PG.el("p", { class: "muted", text: "No approval was required for this action." });
      apPanel.body.appendChild(apNone);
      apPanel.body.appendChild(ap.table);

      var upPanel = PG.panel("Upstream");
      var up = makeKV(["Status", "Reference", "Executed", "Failure reason"]);
      upPanel.body.appendChild(up.table);

      var rcPanel = PG.panel("Receipt");
      var rc = makeKV(["Receipt", "Verification"]);
      var rcNone = PG.el("p", { class: "muted", text: "No receipt has been issued." });
      rcPanel.body.appendChild(rcNone);
      rcPanel.body.appendChild(rc.table);

      clear(root);
      root.appendChild(head);
      var split1 = PG.el("div", { class: "split" });
      split1.appendChild(reqPanel.section);
      split1.appendChild(tracePanel.section);
      var split2 = PG.el("div", { class: "split" });
      split2.appendChild(apPanel.section);
      split2.appendChild(upPanel.section);
      root.appendChild(split1);
      root.appendChild(split2);
      root.appendChild(rcPanel.section);

      function rowFactory(item) {
        var tr = PG.el("tr");
        tr._c = [PG.el("td", { class: "num" }), PG.el("td"), PG.el("td", { class: "mono" }), PG.el("td")];
        tr._c.forEach(function (c) { tr.appendChild(c); });
        return tr;
      }
      function rowUpdate(tr, item) {
        PG.text(tr._c[0], String(item.idx));
        PG.text(tr._c[1], item.name);
        PG.text(tr._c[2], item.code);
        if (tr._res !== item.result) {
          tr._res = item.result;
          clear(tr._c[3]);
          tr._c[3].appendChild(resultPill(item.result));
        }
      }
      function rowEmpty() {
        var tr = PG.el("tr");
        tr.appendChild(PG.el("td", { text: "No trace." }));
        return tr;
      }

      function renderVerdict(rid) {
        var v = verified[rid];
        rc.setNode("Verification", rid + ":" + (v ? JSON.stringify(v) : "pending"), function () {
          return v ? PG.verdict(v) : PG.el("span", { class: "muted", text: "Verifying…" });
        });
      }

      function verifyReceipt(rid) {
        if (verifying[rid] || verified[rid]) return;
        verifying[rid] = true;
        PG.api("GET", "/v1/receipts/" + encodeURIComponent(rid)).then(function (r) {
          if (r.status !== 200) throw new Error("receipt");
          return PG.api("POST", "/v1/receipts/verify", r.data);
        }).then(function (r) {
          verified[rid] = r.data;
          verifying[rid] = false;
          if (alive) renderVerdict(rid);
        }).catch(function () {
          verifying[rid] = false;
        });
      }

      function render(a, approval) {
        var currency = a.currency || "USD";
        PG.text(amountEl, PG.money(a.amount_cents, currency));
        if (pillHold._state !== a.state) {
          pillHold._state = a.state;
          clear(pillHold);
          pillHold.appendChild(PG.pill(a.state));
        }
        var agentName = approval && approval.action && approval.action.agent_name;
        req.set("Client action id", a.client_action_id, true);
        req.set("Agent", agentName ? agentName + " (" + a.agent_id + ")" : a.agent_id, false);
        req.set("Endpoint", a.endpoint, true);
        req.set("Payee", a.payee, true);
        req.set("Amount", PG.money(a.amount_cents, currency), true);
        req.set("Currency", currency, false);
        req.set("Risk tier", a.risk_tier, false);
        req.set("Created", PG.datetime(a.created_at), true);

        var reasons = (a.approval && a.approval.reasons) || (approval && approval.reasons) || [];
        PG.reconcile(traceTable.tbody, deriveTrace(a, reasons), function (it) { return it.name; }, rowFactory, rowUpdate, rowEmpty);
        var msg = a.decision && a.decision.message;
        PG.text(traceMsg, msg ? "Decision: " + msg : "");

        if (a.approval) {
          apNone.hidden = true;
          ap.table.hidden = false;
          var st = (approval && approval.status) || a.approval.status;
          ap.setNode("Status", st, function () { return PG.pill(st); });
          ap.setNode("Reasons", reasons.join(","), function () { return chips(reasons); });
          ap.set("Expires", PG.datetime((approval && approval.expires_at) || a.approval.expires_at), true);
          ap.set("Decided by", approval && approval.decided_by, false);
          ap.set("Decided at", approval && approval.decided_at ? PG.datetime(approval.decided_at) : null, true);
          ap.set("Decision note", approval && approval.decision_note, false);
        } else {
          apNone.hidden = false;
          ap.table.hidden = true;
        }

        var ex = a.execution;
        up.set("Status", ex ? ex.upstream_status : null, true);
        up.set("Reference", ex ? ex.upstream_ref : null, true);
        up.set("Executed", ex && ex.executed_at ? PG.datetime(ex.executed_at) : null, true);
        up.set("Failure reason", a.failure_reason, false);

        if (a.receipt) {
          rcNone.hidden = true;
          rc.table.hidden = false;
          var rid = a.receipt.id;
          rc.setNode("Receipt", rid, function () {
            return PG.idCell(rid, { href: "/ui/receipts/" + rid });
          });
          renderVerdict(rid);
          verifyReceipt(rid);
        } else {
          rcNone.hidden = false;
          rc.table.hidden = true;
        }
      }

      var done = false;
      function refresh() {
        if (!alive || busy || done) return Promise.resolve();
        busy = true;
        return PG.api("GET", "/v1/actions/" + encodeURIComponent(id)).then(function (r) {
          if (!alive) return null;
          if (r.status === 404) {
            if (!notFoundShown) {
              notFoundShown = true;
              notFound(root, "action", "/ui", "← Back to console");
            }
            done = true;
            return null;
          }
          if (r.status !== 200) throw new Error("status " + r.status);
          var a = r.data;
          if (a.approval && a.approval.id) {
            return PG.api("GET", "/v1/approvals/" + encodeURIComponent(a.approval.id)).then(function (ar) {
              return { a: a, ap: ar.status === 200 ? ar.data : null };
            });
          }
          return { a: a, ap: null };
        }).then(function (res) {
          if (!res || !alive) return;
          render(res.a, res.ap);
          if (TERMINAL[res.a.state] && (res.a.state !== "executed" || res.a.receipt)) {
            // Stop fetching once settled; the receipt verdict may still be in flight.
            done = true;
          }
        }).catch(function () {
          /* transient; next poll retries */
        }).then(function () { busy = false; });
      }

      refresh();
      PG.poll(refresh, 2000);
    },
    unmount: function () {
      if (this._stop) this._stop();
    }
  };

  PG.registerPage("action", {
    pattern: /^\/ui\/actions\/([^/]+)$/,
    title: "Action",
    mount: function (root, params) { actionPage.mount(root, params); },
    unmount: function () { actionPage.unmount(); }
  });

  // ------------------------------------------------------------ receipt page
  var receiptState = { stop: null };

  function isMono(key, value) {
    // An empty value renders as a dash in the body font, so every empty cell looks the same.
    if (value === null || value === undefined) return false;
    if (typeof value === "number") return true;
    return /(^|_)(id|hash|cents|at|ref)$/.test(key) || key === "endpoint" || key === "payee";
  }

  function fmtValue(key, value, payload) {
    if (value === null || value === undefined) return "—";
    if (key === "amount_cents" && typeof value === "number") {
      return String(value) + " (" + PG.money(value, payload.currency || "USD") + ")";
    }
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  PG.registerPage("receipt", {
    pattern: /^\/ui\/receipts\/([^/]+)$/,
    title: "Receipt",
    mount: function (root, params) {
      var id = idFromPath(params);
      var alive = true;
      receiptState.stop = function () { alive = false; };
      clear(root);
      root.appendChild(PG.el("p", { class: "muted", text: "Loading receipt…" }));

      PG.api("GET", "/v1/receipts/" + encodeURIComponent(id)).then(function (r) {
        if (!alive) return;
        if (r.status === 404) { notFound(root, "receipt", "/ui", "← Back to console"); return; }
        if (r.status !== 200 || !r.data || !r.data.receipt) {
          clear(root);
          var ep = PG.panel("Could not load receipt");
          ep.body.appendChild(PG.el("p", { text: "The server returned status " + r.status + "." }));
          root.appendChild(ep.section);
          return;
        }
        build(r.data);
      }).catch(function () {
        if (!alive) return;
        clear(root);
        var ep = PG.panel("Could not load receipt");
        ep.body.appendChild(PG.el("p", { text: "The request failed. Check the connection and reload." }));
        root.appendChild(ep.section);
      });

      function build(data) {
        var env = data.receipt;
        var payload = env.payload || {};
        clear(root);

        var head = PG.el("div", { class: "page-head" });
        var actionHref = "/ui/actions/" + (payload.action_id || "");
        head.appendChild(backLink(actionHref, "← Action " + (payload.action_id || "")));
        var hid = PG.el("span", { class: "head-id" });
        hid.appendChild(PG.idCell(payload.receipt_id || id));
        head.appendChild(hid);
        root.appendChild(head);

        var pPanel = PG.panel("Payload");
        var table = PG.el("table", { class: "kv" });
        var tbody = PG.el("tbody");
        table.appendChild(tbody);
        Object.keys(payload).forEach(function (key) {
          var tr = PG.el("tr");
          tr.appendChild(PG.el("th", { text: key, attrs: { scope: "row" } }));
          tr.appendChild(PG.el("td", {
            class: isMono(key, payload[key]) ? "mono" : "",
            text: fmtValue(key, payload[key], payload)
          }));
          tbody.appendChild(tr);
        });
        pPanel.body.appendChild(table);

        var sPanel = PG.panel("Signature");
        var skv = PG.el("table", { class: "kv" });
        var sb = PG.el("tbody");
        skv.appendChild(sb);
        var r1 = PG.el("tr");
        r1.appendChild(PG.el("th", { text: "key_id", attrs: { scope: "row" } }));
        r1.appendChild(PG.el("td", { class: env.key_id ? "mono" : "", text: env.key_id || "—" }));
        sb.appendChild(r1);
        sPanel.body.appendChild(skv);
        var sigRow = PG.el("div", { class: "sig-row" });
        sigRow.appendChild(PG.el("div", { class: "sig-label", text: "signature" }));
        var sigLine = PG.el("div", { class: "sig-line" });
        sigLine.appendChild(PG.el("span", { class: "sig", text: env.signature || "" }));
        sigLine.appendChild(PG.copyButton(env.signature || ""));
        sigRow.appendChild(sigLine);
        sPanel.body.appendChild(sigRow);

        var vPanel = PG.panel("Verify");
        var verdictHold = PG.el("div", { class: "verdict-hold" });
        var verifyBtn = PG.el("button", { class: "btn", text: "Verify", attrs: { type: "button" } });
        var tamperBtn = PG.el("button", { class: "btn", text: "Tamper +1¢", attrs: { type: "button", "aria-label": "Tamper copy of receipt " + id + " by 1 cent" } });
        var actions = PG.el("div", { class: "btn-row" });
        actions.appendChild(verifyBtn);
        actions.appendChild(tamperBtn);
        vPanel.body.appendChild(PG.el("p", {
          class: "muted",
          text: "Verify asks the server to check the signature. Tamper +1¢ adds one cent to amount_cents in a copy and verifies that, so it should fail."
        }));
        vPanel.body.appendChild(actions);
        vPanel.body.appendChild(verdictHold);

        function run(body, tampered, button) {
          button.disabled = true;
          PG.api("POST", "/v1/receipts/verify", { receipt: body }).then(function (res) {
            if (!alive) return;
            clear(verdictHold);
            verdictHold.appendChild(PG.verdict(res.data, tampered));
            var ok = res.data && res.data.valid;
            if (tampered) {
              PG.toast(ok ? "Tampered copy verified: unexpected" : "Tamper detected: " + (res.data && res.data.reason) + (res.data && res.data.field ? " at " + res.data.field : ""), ok ? "error" : "ok");
            } else {
              PG.toast(ok ? "Receipt is valid" : "Receipt invalid: " + (res.data && res.data.reason), ok ? "ok" : "error");
            }
          }).catch(function () {
            PG.toast("Verification request failed", "error");
          }).then(function () { button.disabled = false; });
        }

        verifyBtn.addEventListener("click", function () {
          run(env, false, verifyBtn);
        });
        tamperBtn.addEventListener("click", function () {
          var copy = JSON.parse(JSON.stringify(env));
          copy.payload = copy.payload || {};
          copy.payload.amount_cents = (Number(copy.payload.amount_cents) || 0) + 1;
          run(copy, true, tamperBtn);
        });

        root.appendChild(pPanel.section);
        var split = PG.el("div", { class: "split" });
        split.appendChild(sPanel.section);
        split.appendChild(vPanel.section);
        root.appendChild(split);
      }
    },
    unmount: function () {
      if (receiptState.stop) receiptState.stop();
    }
  });
})();
