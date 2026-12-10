(function () {
  "use strict";

  var STATES = ["requested", "allowed", "awaiting_approval", "approved", "denied", "expired", "executed", "failed"];
  var PAGE_SIZE = 20;

  var timer = null;
  var alive = false;
  var sampleDone = false;
  var REDUCED = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function btnEl(cls, text, id) {
    var a = { type: "button" };
    if (id) a.id = id;
    return PG.el("button", { class: cls, text: text, attrs: a });
  }

  function reasonText(r) {
    if (typeof r === "string") return r;
    if (r && typeof r === "object") return r.reason_code || r.code || r.rule || r.message || "reason";
    return String(r);
  }

  function errMsg(res) {
    var d = res && res.data;
    if (d && d.error && d.error.message) return d.error.message;
    if (d && d.error && d.error.code) return d.error.code;
    return "request failed (" + (res ? res.status : "?") + ")";
  }

  function setDisabled(btn, v) {
    if (btn.disabled !== v) btn.disabled = v;
  }

  function clearNode(n) {
    while (n.firstChild) n.removeChild(n.firstChild);
  }

  function link(path, text) {
    return PG.el("a", { href: path, text: text, attrs: { "data-link": "" } });
  }

  PG.registerPage("console", {
    pattern: /^\/ui\/?$/,
    title: "Console",

    mount: function (root, params) {
      alive = true;

      var agentNames = new Map();
      var verdicts = new Map();
      var inflight = new Set();
      var pendingItems = [];
      var actionsData = [];
      var receiptsData = [];
      var verifying = new Set();

      var aPage = { stack: [null], next: null };
      var rPage = { stack: [null], next: null };

      var filters = { state: "", agent: "", text: "", from: "", to: "" };

      /* ---------- layout ---------- */
      var page = PG.el("div", { class: "console" });
      root.appendChild(page);

      /* ---------- guide + stats ---------- */
      var guide = PG.el("section", { class: "guide" });
      guide.appendChild(PG.el("h2", { class: "guide-title", text: "Every payment an agent makes goes through a policy, a human when needed, and a signed receipt." }));
      var steps = PG.el("ol", { class: "guide-steps" });
      var stepEls = [];
      [["1", "Send an agent payment", "Use Run demo action below."],
       ["2", "Approve or deny it", "Use the approval cards below."],
       ["3", "Verify the receipt", "Check the Receipts panel, or tamper with one on its receipt page."]].forEach(function (s) {
        var li = PG.el("li", { class: "guide-step" });
        li.appendChild(PG.el("span", { class: "step-n", text: s[0] }));
        var tx = PG.el("div", { class: "step-text" });
        tx.appendChild(PG.el("strong", { text: s[1] }));
        tx.appendChild(PG.el("span", { class: "step-hint", text: s[2] }));
        li.appendChild(tx);
        steps.appendChild(li);
        stepEls.push(li);
      });
      guide.appendChild(steps);
      var guideFoot = PG.el("div", { class: "guide-foot" });
      guideFoot.appendChild(PG.el("p", { class: "guide-note", text: "Everything here hits the real engine; only the bank on the other side is a mock." }));
      var sampleBtn = btnEl("btn ghost", "Load sample activity", "sample-run");
      guideFoot.appendChild(sampleBtn);
      var sampleStatus = PG.el("span", { class: "sample-status" });
      sampleStatus.setAttribute("aria-live", "polite");
      guideFoot.appendChild(sampleStatus);
      guide.appendChild(guideFoot);
      page.appendChild(guide);

      function markStep(i) {
        if (stepEls[i] && !stepEls[i].classList.contains("done")) stepEls[i].classList.add("done");
      }

      var statsEl = PG.el("section", { class: "stats", attrs: { "aria-label": "Live stats" } });
      var statDefs = [["held", "Held for approval"], ["executed", "Executed"], ["denied", "Denied"], ["upstream", "Upstream calls"], ["receipts", "Receipts"]];
      var statRefs = {};
      statDefs.forEach(function (d) {
        var box = PG.el("div", { class: "stat" });
        var num = PG.el("div", { class: "stat-n", text: "-" });
        box.appendChild(num);
        box.appendChild(PG.el("div", { class: "stat-l", text: d[1] }));
        statsEl.appendChild(box);
        statRefs[d[0]] = num;
      });
      page.appendChild(statsEl);

      function setStat(key, n) {
        var el = statRefs[key];
        if (el._v === n) return;
        var from = el._v;
        el._v = n;
        if (el._raf) cancelAnimationFrame(el._raf);
        if (REDUCED || typeof from !== "number") { PG.text(el, String(n)); return; }
        var t0 = performance.now();
        (function step(now) {
          var k = Math.min(1, (now - t0) / 400);
          PG.text(el, String(Math.round(from + (n - from) * k)));
          if (k < 1 && alive) el._raf = requestAnimationFrame(step); else el._raf = 0;
        })(t0);
      }

      function updateStats(actions, upstream) {
        var held = 0, executed = 0, denied = 0, receipts = 0;
        actions.forEach(function (a) {
          if (a.state === "awaiting_approval") held++;
          else if (a.state === "executed") executed++;
          else if (a.state === "denied") denied++;
          if (a.receipt && a.receipt.id) receipts++;
        });
        setStat("held", held);
        setStat("executed", executed);
        setStat("denied", denied);
        setStat("receipts", receipts);
        if (upstream && typeof upstream.calls === "number") setStat("upstream", upstream.calls);
      }

      /* ---------- pending approvals ---------- */
      var approverInput = PG.el("input", {
        attrs: { id: "approver", type: "text", value: "operator", autocomplete: "off", "aria-label": "Approve as" }
      });
      approverInput.value = "operator";
      var approverLabel = PG.el("label", { text: "Approve as", attrs: { for: "approver" } });
      var pendingPanel = PG.panel("Pending approvals", { count: true, actions: [approverLabel, approverInput] });
      var cardsEl = PG.el("div", { attrs: { id: "approval-cards" } });
      pendingPanel.body.appendChild(cardsEl);
      page.appendChild(pendingPanel.section);

      function emptyCards() {
        var d = PG.el("div", { class: "empty-state" });
        d.appendChild(PG.el("p", { class: "empty", text: "Nothing waiting for a human." }));
        var b = btnEl("btn", "Run demo action");
        b.addEventListener("click", runDemo);
        d.appendChild(b);
        return d;
      }

      function decide(item, verb) {
        var id = item.id;
        if (inflight.has(id)) return;
        inflight.add(id);
        renderCards();
        var body = { decided_by: PG.approver() || "operator" };
        PG.api("POST", "/v1/approvals/" + encodeURIComponent(id) + "/" + verb, body).then(function (res) {
          if (res.status >= 200 && res.status < 300) {
            PG.toast((verb === "approve" ? "Approved " : "Denied ") + id, "ok");
            markStep(1);
          } else if (res.status === 409) {
            var st = res.data && res.data.error && res.data.error.details && res.data.error.details.status;
            PG.toast("Approval already " + (st || "decided"), "error");
          } else {
            PG.toast("Could not " + verb + ": " + errMsg(res), "error");
          }
        }).catch(function (e) {
          PG.toast("Could not " + verb + ": " + (e && e.message ? e.message : "error"), "error");
        }).then(function () {
          inflight.delete(id);
          if (!alive) return;
          renderCards();
          refresh();
        });
      }

      function createCard(item) {
        var card = PG.el("article", { class: "approval", attrs: { tabindex: "0" } });
        var amount = PG.el("div", { class: "amount" });
        var agent = PG.el("div", { class: "agent" });
        var payee = PG.el("div", { class: "payee" });
        var chips = PG.el("div", { class: "chips" });
        var why = PG.el("div", { class: "why" });
        var expires = PG.el("div", { class: "expires" });
        var meta = PG.el("div", { class: "meta" });
        // One labelled line per id, so the two ids never run together.
        [["Approval", PG.idCell(item.id)],
         ["Action", PG.idCell(item.action.id, { href: "/ui/actions/" + item.action.id })]].forEach(function (pair) {
          var line = PG.el("div", { class: "meta-line" });
          line.appendChild(PG.el("span", { class: "meta-label", text: pair[0] }));
          line.appendChild(pair[1]);
          meta.appendChild(line);
        });
        var actions = PG.el("div", { class: "actions" });
        var approveBtn = PG.el("button", { class: "btn primary approve", text: "Approve", attrs: { type: "button", "aria-label": "Approve" } });
        var denyBtn = PG.el("button", { class: "btn deny", text: "Deny", attrs: { type: "button", "aria-label": "Deny" } });
        approveBtn.addEventListener("click", function () { decide(card._item, "approve"); });
        denyBtn.addEventListener("click", function () { decide(card._item, "deny"); });
        actions.appendChild(approveBtn);
        actions.appendChild(denyBtn);
        [amount, agent, payee, chips, why, expires, meta, actions].forEach(function (n) { card.appendChild(n); });
        card._refs = { amount: amount, agent: agent, payee: payee, chips: chips, why: why, expires: expires, approveBtn: approveBtn, denyBtn: denyBtn, chipKey: null };
        return card;
      }

      function timeLeft(iso) {
        var ms = new Date(iso).getTime() - Date.now();
        if (isNaN(ms)) return "";
        if (ms <= 0) return "expired";
        return PG.duration(Math.floor(ms / 1000)) + " left";
      }

      function updateCard(card, item) {
        card._item = item;
        var r = card._refs;
        var a = item.action || {};
        PG.text(r.amount, PG.money(a.amount_cents, a.currency));
        PG.text(r.agent, a.agent_name || a.agent_id || "");
        PG.text(r.payee, "to " + a.payee + " via " + a.endpoint);
        var reasons = (item.reasons || []).map(reasonText);
        var ck = reasons.join("|");
        if (r.chipKey !== ck) {
          r.chipKey = ck;
          clearNode(r.chips);
          reasons.forEach(function (t) { r.chips.appendChild(PG.chip(t)); });
        }
        var why = [];
        if (reasons.indexOf("requires_approval") !== -1) why.push("at or above the approval threshold");
        if (reasons.indexOf("high_risk_tier") !== -1) why.push("high risk tier");
        PG.text(r.why, why.length ? "Held: " + why.join("; ") : "Held for a human decision");
        PG.text(r.expires, timeLeft(item.expires_at));
        var busy = inflight.has(item.id);
        r.approveBtn.setAttribute("aria-label", "Approve " + item.id);
        r.denyBtn.setAttribute("aria-label", "Deny " + item.id);
        setDisabled(r.approveBtn, busy);
        setDisabled(r.denyBtn, busy);
      }

      function renderCards() {
        PG.reconcile(cardsEl, pendingItems, function (i) { return i.id; }, createCard, updateCard, emptyCards);
        pendingPanel.setCount(pendingItems.length);
      }

      cardsEl.addEventListener("keydown", function (ev) {
        if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
        var t = ev.target;
        if (!t || !t.classList || !t.classList.contains("approval")) return;
        var k = ev.key;
        if (k !== "a" && k !== "d") return;
        ev.preventDefault();
        if (t._item) decide(t._item, k === "a" ? "approve" : "deny");
      });

      timer = setInterval(function () {
        var cards = cardsEl.querySelectorAll("article.approval");
        for (var i = 0; i < cards.length; i++) {
          var c = cards[i];
          if (c._item && c._refs) PG.text(c._refs.expires, timeLeft(c._item.expires_at));
        }
      }, 1000);

      /* ---------- demo panel ---------- */
      var demoPanel = PG.panel("Run a demo action");
      var demoBtn = btnEl("btn", "Run demo action", "demo-run");
      var demoResult = PG.el("p", { class: "demo-result" });
      demoPanel.body.appendChild(PG.el("p", { class: "muted", text: "Creates a throwaway policy and agent, then sends a 300.00 USD transfer that needs approval." }));
      demoPanel.body.appendChild(demoBtn);
      demoPanel.body.appendChild(demoResult);
      page.appendChild(demoPanel.section);

      var demoAgentKey = null;
      var demoPrefix = null;
      var demoCount = 0;
      var demoProvision = null;

      function rand() {
        return Math.random().toString(36).slice(2, 8);
      }

      function provisionAgent(tag) {
        return PG.api("POST", "/v1/admin/policies", {
          name: tag,
          currency: "USD",
          max_amount_cents: 50000,
          window_cap_cents: 10000000,
          window_seconds: 86400,
          require_approval_above_cents: 20000,
          max_risk_tier: "medium",
          endpoint_allowlist: ["POST /v1/transfers"],
          payee_allowlist: ["acct_vendor_a", "acct_vendor_b"]
        }).then(function (res) {
          if (res.status !== 201) throw new Error(errMsg(res));
          return PG.api("POST", "/v1/admin/agents", { name: tag, policy_id: res.data.id });
        }).then(function (res) {
          if (res.status !== 201 || !res.data.api_key) throw new Error(errMsg(res));
          return res.data.api_key;
        });
      }

      function provision() {
        if (demoProvision) return demoProvision;
        var tag = "ui-demo-" + rand();
        demoPrefix = tag;
        demoProvision = provisionAgent(tag).then(function (k) {
          demoAgentKey = k;
        }).catch(function (e) {
          demoProvision = null;
          demoAgentKey = null;
          throw e;
        });
        return demoProvision;
      }

      function showDemoResult(act) {
        clearNode(demoResult);
        var reason = act.decision && act.decision.reason_code ? act.decision.reason_code : "";
        demoResult.appendChild(PG.pill(act.state));
        demoResult.appendChild(document.createTextNode(" " + reason + " "));
        demoResult.appendChild(link("/ui/actions/" + act.id, "View action " + act.id));
      }

      function runDemo() {
        if (demoBusy) return;
        demoBusy = true;
        setDisabled(demoBtn, true);
        PG.text(demoResult, "Working...");
        provision().then(function () {
          demoCount += 1;
          return PG.apiAs(demoAgentKey, "POST", "/v1/actions", {
            client_action_id: demoPrefix + "-" + demoCount,
            endpoint: "POST /v1/transfers",
            payee: "acct_vendor_b",
            amount_cents: 30000,
            currency: "USD",
            risk_tier: "low"
          });
        }).then(function (res) {
          if (res.status >= 200 && res.status < 300 && res.data && res.data.id) {
            showDemoResult(res.data);
            PG.toast("Demo action submitted", "ok");
            markStep(0);
          } else {
            PG.text(demoResult, "Demo action failed: " + errMsg(res));
            PG.toast("Demo action failed", "error");
          }
        }).catch(function (e) {
          PG.text(demoResult, "Demo failed: " + (e && e.message ? e.message : "error"));
          PG.toast("Demo failed", "error");
        }).then(function () {
          demoBusy = false;
          if (!alive) return;
          setDisabled(demoBtn, false);
          refresh();
        });
      }
      var demoBusy = false;
      demoBtn.addEventListener("click", runDemo);

      /* ---------- sample activity ---------- */
      var sampling = false;
      function loadSample() {
        if (sampling) return;
        sampling = true;
        setDisabled(sampleBtn, true);
        clearNode(sampleStatus);
        sampleStatus.appendChild(document.createTextNode("Loading sample activity"));
        var dots = PG.el("span", { class: "dots" });
        dots.appendChild(PG.el("span", { text: "." }));
        dots.appendChild(PG.el("span", { text: "." }));
        dots.appendChild(PG.el("span", { text: "." }));
        sampleStatus.appendChild(dots);
        var tag = "sample-" + rand();
        var key = null;
        function send(sfx, payee, amount) {
          return PG.apiAs(key, "POST", "/v1/actions", {
            client_action_id: tag + "-" + sfx,
            endpoint: "POST /v1/transfers",
            payee: payee,
            amount_cents: amount,
            currency: "USD",
            risk_tier: "low"
          }).then(function (res) {
            if (!(res.status >= 200 && res.status < 300)) throw new Error(errMsg(res));
            return res;
          });
        }
        provisionAgent(tag).then(function (k) {
          key = k;
          return send("a", "acct_vendor_a", 12000);
        }).then(function () {
          return send("b", "acct_vendor_a", 75000);
        }).then(function () {
          return send("c", "acct_vendor_b", 30000);
        }).then(function () {
          return send("d", "acct_vendor_a", 45000);
        }).then(function () {
          return send("a", "acct_vendor_a", 12000);
        }).then(function () {
          PG.toast("Sample activity loaded", "ok");
          markStep(0);
        }).catch(function (e) {
          PG.toast("Sample activity failed: " + (e && e.message ? e.message : "error"), "error");
        }).then(function () {
          sampling = false;
          if (!alive) return;
          clearNode(sampleStatus);
          setDisabled(sampleBtn, false);
          refresh();
        });
      }
      sampleBtn.addEventListener("click", loadSample);

      /* ---------- filter bar ---------- */
      var form = PG.el("form", { class: "filters", attrs: { id: "filters", autocomplete: "off" } });
      var stateSel = PG.el("select", { attrs: { id: "filter-state", "aria-label": "State" } });
      stateSel.appendChild(PG.el("option", { text: "All states", attrs: { value: "" } }));
      STATES.forEach(function (s) { stateSel.appendChild(PG.el("option", { text: s, attrs: { value: s } })); });
      var agentSel = PG.el("select", { attrs: { id: "filter-agent", "aria-label": "Agent" } });
      agentSel.appendChild(PG.el("option", { text: "All agents", attrs: { value: "" } }));
      var textIn = PG.el("input", { attrs: { id: "filter-text", type: "search", placeholder: "Search id or client id", "aria-label": "Search ids" } });
      var fromIn = PG.el("input", { attrs: { id: "filter-from", type: "date", "aria-label": "From date" } });
      var toIn = PG.el("input", { attrs: { id: "filter-to", type: "date", "aria-label": "To date" } });
      [["State", stateSel, "filter-state"], ["Agent", agentSel, "filter-agent"], ["Search", textIn, "filter-text"], ["From", fromIn, "filter-from"], ["To", toIn, "filter-to"]].forEach(function (f) {
        var fld = PG.el("div", { class: "field" });
        fld.appendChild(PG.el("label", { text: f[0], attrs: { for: f[2] } }));
        fld.appendChild(f[1]);
        form.appendChild(fld);
      });
      page.appendChild(form);
      form.addEventListener("submit", function (ev) { ev.preventDefault(); });

      function filtersChanged() {
        filters.state = stateSel.value;
        filters.agent = agentSel.value;
        filters.text = textIn.value.trim().toLowerCase();
        filters.from = fromIn.value;
        filters.to = toIn.value;
        aPage = { stack: [null], next: null };
        rPage = { stack: [null], next: null };
        refresh();
      }
      stateSel.addEventListener("change", filtersChanged);
      agentSel.addEventListener("change", filtersChanged);
      textIn.addEventListener("input", filtersChanged);
      fromIn.addEventListener("change", filtersChanged);
      toIn.addEventListener("change", filtersChanged);

      var agentKey = "";
      function syncAgentOptions(list) {
        var key = list.map(function (a) { return a.id + ":" + a.name; }).join("|");
        if (key === agentKey) return;
        agentKey = key;
        var cur = agentSel.value;
        while (agentSel.options.length > 1) agentSel.remove(1);
        list.forEach(function (a) { agentSel.appendChild(PG.el("option", { text: a.name || a.id, attrs: { value: a.id } })); });
        agentSel.value = cur;
        if (agentSel.value !== cur) {
          agentSel.value = "";
          filters.agent = "";
        }
      }

      function passes(act) {
        if (filters.agent && act.agent_id !== filters.agent) return false;
        if (filters.text) {
          var hay = [act.id, act.client_action_id, act.receipt && act.receipt.id].join(" ").toLowerCase();
          if (hay.indexOf(filters.text) === -1) return false;
        }
        var day = (act.created_at || "").slice(0, 10);
        if (filters.from && day < filters.from) return false;
        if (filters.to && day > filters.to) return false;
        return true;
      }

      /* ---------- split: actions + receipts ---------- */
      var split = PG.el("div", { class: "split" });
      page.appendChild(split);

      var prevA = PG.el("button", { class: "btn small", text: "Prev", attrs: { id: "actions-prev", type: "button", "aria-label": "Previous page of actions" } });
      var nextA = PG.el("button", { class: "btn small", text: "Next", attrs: { id: "actions-next", type: "button", "aria-label": "Next page of actions" } });
      var actionsPanel = PG.panel("Actions", { count: true, actions: [prevA, nextA] });
      var actionsTable = PG.table({ columns: [
        { label: "Id", cls: "c-act-id" },
        { label: "Agent", cls: "c-act-agent", narrowHide: true },
        { label: "Amount", cls: "c-act-amount", align: "right" },
        { label: "State", cls: "c-act-state" },
        { label: "Age", cls: "c-act-age", narrowHide: true }
      ] });
      actionsPanel.body.appendChild(actionsTable.table);
      split.appendChild(actionsPanel.section);

      var verifyAll = PG.el("button", { class: "btn", text: "Verify all", attrs: { id: "verify-all", type: "button", "aria-label": "Verify all receipts" } });
      var prevR = PG.el("button", { class: "btn small", text: "Prev", attrs: { id: "receipts-prev", type: "button", "aria-label": "Previous page of receipts" } });
      var nextR = PG.el("button", { class: "btn small", text: "Next", attrs: { id: "receipts-next", type: "button", "aria-label": "Next page of receipts" } });
      var receiptsPanel = PG.panel("Receipts", { count: true, actions: [verifyAll, prevR, nextR] });
      var receiptsTable = PG.table({ columns: [
        { label: "Receipt", cls: "c-rcp-id" },
        { label: "Action", cls: "c-rcp-action", narrowHide: true },
        { label: "Amount", cls: "c-rcp-amount", align: "right" },
        { label: "Check", cls: "c-rcp-check" }
      ] });
      receiptsPanel.body.appendChild(receiptsTable.table);
      split.appendChild(receiptsPanel.section);

      function emptyRow(cols, text, btnText, handler) {
        return function () {
          var tr = PG.el("tr", { class: "empty-row" });
          var td = PG.el("td", { attrs: { colspan: String(cols) } });
          td.appendChild(PG.el("p", { class: "empty", text: text }));
          if (btnText) {
            var b = btnEl("btn", btnText);
            b.addEventListener("click", handler);
            td.appendChild(b);
          }
          tr.appendChild(td);
          return tr;
        };
      }
      var emptyActionsAny = emptyRow(5, "No actions yet. Send one to see it here.", "Run demo action", runDemo);
      var emptyActionsFiltered = emptyRow(5, "No actions match these filters.");
      var emptyReceiptsAny = emptyRow(4, "Receipts appear when an action executes.", "Load sample activity", loadSample);

      function agentName(id) {
        return agentNames.get(id) || id;
      }

      function createActionRow(act) {
        var tr = PG.el("tr");
        var tdId = PG.el("td");
        tdId.appendChild(PG.idCell(act.id, { href: "/ui/actions/" + act.id, copy: false }));
        var tdAgent = PG.el("td", { class: "agent-cell" });
        var tdAmt = PG.el("td", { class: "num mono" });
        var tdState = PG.el("td");
        var tdAge = PG.el("td", { class: "age" });
        [tdId, tdAgent, tdAmt, tdState, tdAge].forEach(function (n) { tr.appendChild(n); });
        tr._refs = { agent: tdAgent, amt: tdAmt, state: tdState, age: tdAge, stateKey: null };
        return tr;
      }

      function updateActionRow(tr, act) {
        var r = tr._refs;
        PG.text(r.agent, agentName(act.agent_id));
        PG.text(r.amt, PG.money(act.amount_cents, act.currency));
        if (r.stateKey !== act.state) {
          r.stateKey = act.state;
          clearNode(r.state);
          r.state.appendChild(PG.pill(act.state));
        }
        PG.text(r.age, PG.ago(act.created_at));
      }

      function renderVerdict(span, id) {
        var v = verdicts.get(id);
        var key = v ? (v.valid ? "ok" : "bad:" + v.reason + ":" + (v.field || "")) : "";
        if (span._k === key) return;
        span._k = key;
        clearNode(span);
        if (v) span.appendChild(PG.verdict(v));
      }

      function createReceiptRow(act) {
        var rid = act.receipt.id;
        var tr = PG.el("tr");
        var tdR = PG.el("td");
        tdR.appendChild(PG.idCell(rid, { href: "/ui/receipts/" + rid, copy: false }));
        var tdA = PG.el("td");
        tdA.appendChild(PG.idCell(act.id, { href: "/ui/actions/" + act.id, copy: false }));
        var tdAmt = PG.el("td", { class: "num mono" });
        var tdCheck = PG.el("td", { class: "check" });
        var btn = PG.el("button", { class: "btn small verify", text: "Verify", attrs: { type: "button", "aria-label": "Verify receipt " + rid } });
        var vspan = PG.el("span", { class: "verdict-slot" });
        btn.addEventListener("click", function () {
          verifyOne(rid).then(function (v) {
            if (v) PG.toast(v.valid ? "Receipt valid" : "Receipt invalid: " + v.reason, v.valid ? "ok" : "error");
          });
        });
        tdCheck.appendChild(btn);
        tdCheck.appendChild(vspan);
        [tdR, tdA, tdAmt, tdCheck].forEach(function (n) { tr.appendChild(n); });
        tr._refs = { amt: tdAmt, btn: btn, vspan: vspan, rid: rid };
        return tr;
      }

      function updateReceiptRow(tr, act) {
        var r = tr._refs;
        PG.text(r.amt, PG.money(act.amount_cents, act.currency));
        setDisabled(r.btn, verifying.has(r.rid));
        renderVerdict(r.vspan, r.rid);
      }

      function renderActions() {
        var rows = actionsData.filter(passes);
        PG.reconcile(actionsTable.tbody, rows, function (a) { return a.id; }, createActionRow, updateActionRow, (filters.state || filters.agent || filters.text || filters.from || filters.to) ? emptyActionsFiltered : emptyActionsAny);
        actionsPanel.setCount(rows.length);
        setDisabled(prevA, aPage.stack.length <= 1);
        setDisabled(nextA, !aPage.next);
      }

      function visibleReceipts() {
        return receiptsData.filter(function (a) { return a.receipt && a.receipt.id && passes(a); });
      }

      function renderReceipts() {
        var rows = visibleReceipts();
        PG.reconcile(receiptsTable.tbody, rows, function (a) { return a.receipt.id; }, createReceiptRow, updateReceiptRow, emptyReceiptsAny);
        receiptsPanel.setCount(rows.length);
        setDisabled(prevR, rPage.stack.length <= 1);
        setDisabled(nextR, !rPage.next);
        setDisabled(verifyAll, rows.length === 0);
      }

      prevA.addEventListener("click", function () {
        if (aPage.stack.length > 1) { aPage.stack.pop(); aPage.next = null; refresh(); }
      });
      nextA.addEventListener("click", function () {
        if (aPage.next) { aPage.stack.push(aPage.next); aPage.next = null; refresh(); }
      });
      prevR.addEventListener("click", function () {
        if (rPage.stack.length > 1) { rPage.stack.pop(); rPage.next = null; refresh(); }
      });
      nextR.addEventListener("click", function () {
        if (rPage.next) { rPage.stack.push(rPage.next); rPage.next = null; refresh(); }
      });

      /* ---------- verify ---------- */
      function verifyOne(rid) {
        if (verifying.has(rid)) return Promise.resolve(null);
        verifying.add(rid);
        renderReceipts();
        return PG.api("GET", "/v1/receipts/" + encodeURIComponent(rid)).then(function (res) {
          if (res.status !== 200) throw new Error(errMsg(res));
          return PG.api("POST", "/v1/receipts/verify", res.data);
        }).then(function (res) {
          if (res.status !== 200) throw new Error(errMsg(res));
          verdicts.set(rid, res.data);
          if (res.data && res.data.valid) markStep(2);
          return res.data;
        }).catch(function (e) {
          PG.toast("Verify failed: " + (e && e.message ? e.message : "error"), "error");
          return null;
        }).then(function (v) {
          verifying.delete(rid);
          if (alive) renderReceipts();
          return v;
        });
      }

      verifyAll.addEventListener("click", function () {
        var ids = visibleReceipts().map(function (a) { return a.receipt.id; });
        if (!ids.length) return;
        setDisabled(verifyAll, true);
        Promise.all(ids.map(verifyOne)).then(function (out) {
          var ok = 0, bad = 0;
          out.forEach(function (v) { if (v) { if (v.valid) ok++; else bad++; } });
          PG.toast(ok + " valid, " + bad + " invalid", bad ? "error" : "ok");
          if (alive) renderReceipts();
        });
      });

      /* ---------- data loading ---------- */
      function actionsUrl(state, page) {
        var q = "limit=" + PAGE_SIZE;
        if (state) q += "&state=" + encodeURIComponent(state);
        var cur = page.stack[page.stack.length - 1];
        if (cur) q += "&cursor=" + encodeURIComponent(cur);
        return "/v1/actions?" + q;
      }

      function refresh() {
        var aStack = aPage, rStack = rPage;
        return Promise.all([
          PG.api("GET", "/v1/approvals?status=pending&limit=50"),
          PG.api("GET", actionsUrl(filters.state, aPage)),
          PG.api("GET", actionsUrl("executed", rPage)),
          PG.api("GET", "/v1/admin/agents"),
          PG.api("GET", "/v1/actions?limit=100"),
          PG.api("GET", "/mock/v1/_stats")
        ]).then(function (rs) {
          if (!alive) return;
          var agentList = rs[3].data && (Array.isArray(rs[3].data) ? rs[3].data : rs[3].data.agents);
          if (rs[3].status === 200 && agentList) {
            var list = agentList;
            agentNames.clear();
            list.forEach(function (a) { agentNames.set(a.id, a.name); });
            syncAgentOptions(list);
          }
          if (rs[0].status === 200 && rs[0].data) {
            pendingItems = rs[0].data.approvals || [];
            renderCards();
          }
          if (rs[1].status === 200 && rs[1].data && aStack === aPage) {
            actionsData = rs[1].data.actions || [];
            aPage.next = rs[1].data.next_cursor || null;
            renderActions();
          }
          if (rs[4].status === 200 && rs[4].data) {
            var all = rs[4].data.actions || [];
            updateStats(all, rs[5].status === 200 ? rs[5].data : null);
            if (!all.length && !sampleDone) {
              sampleDone = true;
              loadSample();
            }
          }
          if (rs[2].status === 200 && rs[2].data && rStack === rPage) {
            receiptsData = rs[2].data.actions || [];
            rPage.next = rs[2].data.next_cursor || null;
            renderReceipts();
          }
        });
      }

      renderCards();
      renderActions();
      renderReceipts();
      PG.poll(refresh, 2000);
    },

    unmount: function () {
      alive = false;
      if (timer) {
        clearInterval(timer);
        timer = null;
      }
    }
  });
})();
