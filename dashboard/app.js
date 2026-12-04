/* Finances dashboard. Reads /api/data; writes keep/cancel decisions and category fixes back. */
(function () {
  "use strict";
  const { money } = window.Charts;
  const $ = id => document.getElementById(id);
  const TABS = ["today", "calendar", "budget", "health", "subs", "spending", "settings"];
  // small view choices (which lists are open) kept in this browser only
  function recall(key, fallback) { try { const v = JSON.parse(localStorage.getItem("fin." + key)); return v == null ? fallback : v; } catch (e) { return fallback; } }
  function remember(key, value) { try { localStorage.setItem("fin." + key, JSON.stringify(value)); } catch (e) { /* private mode: fine */ } }
  const state = {
    data: null, range: "12m", account: "all", recurringFilter: "all", hasData: false,
    tab: (TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "today"),
    calMonth: null, calDay: null, calByDate: new Map(), calProj: new Map(), projAcct: "all", groupsOpen: { interest: false, spending: false }, todoAll: false, quadAll: false,
    editBalances: false, listsOpen: new Set(), autoSynced: false, acctRange: recall("acctRange", "payday"), acctOpen: recall("acctOpen", {}),
    dayLimit: recall("dayLimit", ""), budgetEdits: {}, balanceEdits: {}, matchEdits: {}, periodOpen: {}, subsView: recall("subsView", "cards"),
    bank: { busy: false, note: "", noteIsError: false, manage: false, confirmDisconnect: false, tokenDraft: "" },
    txSearch: "", txCategory: "all", txLimit: 100, expanded: new Set(), tables: new Set(),
  };
  const RANGES = [["30d", "Last 30 days"], ["3m", "Last 3 months"], ["12m", "Last 12 months"], ["all", "All"]];
  const DECISIONS = [["keep", "Keep"], ["cancel", "Cancel"], ["canceled", "Canceled"]];

  // ---------- helpers
  function el(tag, props, ...kids) {
    const n = document.createElement(tag);
    const p = props || {};
    if (p.class) n.className = p.class;
    if (p.text != null) n.textContent = p.text;
    if (p.title) n.title = p.title;
    for (const [k, v] of Object.entries(p.attrs || {})) n.setAttribute(k, v);
    for (const [k, v] of Object.entries(p.on || {})) n.addEventListener(k, v);
    for (const kid of kids) if (kid != null) n.append(kid);
    return n;
  }
  const whole = c => money(c, { cents: false });
  const code = t => el("code", { text: t });
  function parseDate(s) { const [y, m, d] = s.split("-").map(Number); return new Date(y, m - 1, d); }
  function fmtDate(s) { return s ? parseDate(s).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "—"; }
  function shortDate(s) { return s ? parseDate(s).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "—"; }
  const accountName = id => (state.data.accounts.find(a => a.id === id) || { name: id }).name;
  const shortAccount = id => accountName(id).replace("Wells Fargo", "WF").replace("Everyday Checking", "checking")
    .replace("business checking", "business").replace(/ \(.*\)$/, "");
  const isLive = s => !s.stopped && !s.possible && s.status !== "ignore";
  const counts = s => !s.stopped && !s.possible && !["canceled", "ignore"].includes(s.status);

  async function load() {
    $("app").setAttribute("aria-busy", "true");
    try {
      const res = await fetch("/api/data", { cache: "no-store" });
      const data = await res.json();
      if (!res.ok || data.error) throw new Error(data.error || "The dashboard could not load its data.");
      state.data = data;
      $("app").hidden = false;
      render();
      $("load-error").hidden = true;
      maybeAutoSync();
      return true;
    } catch (e) {
      state.data = null;
      state.hasData = false;
      $("app").hidden = true;  // a previous reassuring verdict is unsafe after a failed reload
      $("subtitle").textContent = "Dashboard unavailable";
      const box = $("load-error");
      box.hidden = false;
      box.replaceChildren(el("h2", { text: "Could not load your data" }),
        el("p", { text: e.message || "Check that the dashboard server is still running." }),
        el("button", { class: "btn", text: "Try again", attrs: { type: "button" }, on: { click: load } }));
      return false;
    } finally {
      $("app").setAttribute("aria-busy", "false");
    }
  }

  function requestNote(message) {
    $("request-status").textContent = message;
    $("request-status").hidden = !message;
  }

  async function post(path, body, onSaved) {
    $("app").setAttribute("aria-busy", "true");
    requestNote("");
    try {
      const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Finances": "1" },
        body: JSON.stringify(body) });
      const out = await res.json();
      if (!res.ok || !out.ok) {
        if (out.code === "invalid_config") await load();
        throw new Error(out.error || "The dashboard could not save that change.");
      }
      if (onSaved) onSaved();
      await load();
      return true;
    } catch (e) {
      requestNote("That did not save: " + (e.message || "Check that the dashboard server is still running."));
      return false;
    } finally {
      $("app").setAttribute("aria-busy", "false");
    }
  }
  const decide = (key, status) => post("/api/status", { key, status });

  // ---------- top
  function financialWarnings() {
    const h = state.data.health || {};
    const quality = h.data_quality || {};
    const warnings = [...new Set([...(quality.warnings || []), ...(h.warnings || []), ...((h.projection || {}).warnings || [])])];
    if (quality.status === "unknown" && !warnings.length) warnings.push("Some financial information is unknown. Confirm it before relying on the forecast.");
    return warnings;
  }
  function renderFinancialWarnings() {
    let box = $("financial-warnings");
    if (!box) {
      box = el("div", { class: "bank-alert", attrs: { id: "financial-warnings", role: "status" } });
      $("app").prepend(box);
    }
    const warnings = financialWarnings();
    box.hidden = !warnings.length;
    box.replaceChildren(el("strong", { text: "Check these limits before relying on the forecast:" }),
      el("ul", {}, ...warnings.map(text => el("li", { text }))));
  }
  function render() {
    const d = state.data;
    renderFinancialWarnings();
    $("demo-banner").hidden = !d.demo;
    const n = d.transactions.length;
    $("subtitle").textContent = n
      ? `${n.toLocaleString()} transactions, ${fmtDate(d.range.from)} to ${fmtDate(d.range.to)}` +
        (d.last_import ? ` · imported ${fmtDate(d.last_import.slice(0, 10))}` : "")
      : "No data yet";
    state.hasData = n > 0;
    if (state.hasData) {
      if (d.health) renderHealth();
      renderSubs(); renderWaste(); renderSpending();
      applyToggles();
    } else {
      // First run: there is nothing to chart yet, but Settings has to work, because that is where the banks get connected.
      renderEmpty();
      if (d.health) { renderBalances(); renderBank(); renderSettings(); }
    }
    applyTab();
  }

  // The card shown on every tab except Settings until the first transactions arrive: what to do next.
  function renderEmpty() {
    const box = $("empty");
    if (state.data.demo) {
      box.replaceChildren(el("h2", { text: "No demo data yet" }),
        el("p", {}, "Run ", code("python3 fin.py demo"), " to make it, then reload this page."));
      return;
    }
    box.replaceChildren(
      el("h2", { text: "No transactions yet" }),
      el("p", { text: "This page fills in once your bank data is here. There are two ways to bring it in." }),
      el("p", {}, el("strong", { text: "Connect your banks. " }),
        "Open Settings and follow the steps under Bank connection. It uses SimpleFIN, which can read your balances and transactions and can't move money. ",
        el("button", { class: "btn small primary", text: "Open Settings", attrs: { type: "button" }, on: { click: () => setTab("settings") } })),
      el("p", {}, el("strong", { text: "Or import CSV files. " }),
        "Download each account's transactions from your bank as a CSV file, put each file in that account's folder inside ", code("inbox/"),
        ", run ", code("python3 fin.py import"), " and reload this page."),
      el("p", { class: "muted small" }, "Either way, list your own accounts in ", code("config/accounts.json"),
        " first. The README section \"Set up config/\" shows how."));
  }

  const HEALTH_ONLY = ["today-section", "agenda-section", "projection-section", "calendar-section", "spend-section", "budget-section", "quadrant-section",
    "hero-section", "cards-section", "health-section", "waste-section", "settings-bank", "settings-balances", "settings-data"];
  const HEALTH_TABS = ["today", "calendar", "budget", "health", "settings"];
  function applyTab() {
    const d = state.data, healthy = !!(d && d.health);
    if (!healthy && HEALTH_TABS.includes(state.tab)) state.tab = "subs";
    document.querySelectorAll("#tabs [data-tab]").forEach(b => {
      b.setAttribute("aria-selected", String(b.dataset.tab === state.tab));
      b.hidden = !healthy && HEALTH_TABS.includes(b.dataset.tab);
    });
    $("settings-btn").hidden = !healthy;
    $("settings-btn").setAttribute("aria-pressed", String(state.tab === "settings"));
    // Until there are transactions only Settings has something to show; every other tab shows the first-run card.
    document.querySelectorAll("main [data-tab]").forEach(sec => {
      sec.hidden = sec.dataset.tab !== state.tab || (!state.hasData && sec.dataset.tab !== "settings") || (HEALTH_ONLY.includes(sec.id) && !healthy) ||
        (sec.id === "projection-section" && !(healthy && d.health.projection && d.health.projection.available));
    });
    $("empty").hidden = !d || state.hasData || (healthy && state.tab === "settings");
  }

  function setTab(t) {
    state.tab = t;
    if (location.hash !== "#" + t) history.replaceState(null, "", "#" + t);
    applyTab();
    if (state.data && state.hasData) render();
    window.scrollTo(0, 0);
  }

  // ---------- money health
  const LEVEL_TEXT = { critical: "Critical", serious: "Serious", warning: "Watch", ok: "OK" };
  const statusBadge = (level, text) => el("span", { class: "badge " + (level === "ok" ? "good" : level), text: text || LEVEL_TEXT[level] });
  const weekday = s => parseDate(s).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
  const KIND_LABEL = { pay: "Payday", card_payment: "Card payment", bill: "Bill from a bank account", charge: "Charge on a card", due: "Payment problem" };
  const isoDay = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const monthPoint = (m, i, value, extra) => {
    const dt = parseDate(m.month + "-01");
    return Object.assign({ label: dt.toLocaleDateString("en-US", { month: "short" }),
      year: i === 0 || dt.getMonth() === 0 ? String(dt.getFullYear()) : "",
      longLabel: dt.toLocaleDateString("en-US", { month: "long", year: "numeric" }), value }, extra || {});
  };

  function renderHealth() {
    renderToday();
    renderAgenda();
    renderProjection();
    renderCalendar();
    renderSpend();
    renderBudget();
    renderQuadrants();
    renderBalances();
    renderBank();
    renderSettings();
    renderHero();
    renderCards();
    renderChecks();
  }

  function mini(label, value, sub, level) {
    return el("div", { class: "mini" }, el("div", { class: "label" }, el("span", { text: label }), level ? statusBadge(level) : null),
      el("div", { class: "value", text: value }), el("div", { class: "sub", text: sub }));
  }

  function renderHero() {
    const h = state.data.health, dr = h.drowning;
    const lvl = $("health-level");
    lvl.className = "health-level lvl-" + h.level;
    lvl.textContent = h.headline;
    const gap = dr.gap_month_cents;
    const historyDays = (h.spending || {}).history_days;
    const history = historyDays > 0 ? `Across ${historyDays} observed days before this month` : "From available transaction history";
    $("hero-figure").replaceChildren(historyDays === 0 ? "Unknown" : gap > 0 ? `−${whole(gap)}` : `+${whole(-gap)}`,
      el("span", { class: "unit", text: historyDays === 0 ? "" : " a month" }));
    $("hero-sub").textContent = historyDays === 0
      ? "No transaction history before the current month is available for this monthly income and spending estimate."
      : gap > 0
      ? `${history}, you spent about ${whole(dr.spend_month_cents)} a month and brought in about ${whole(dr.income_month_cents)}. ` +
        `If that keeps up, it adds up to about ${whole(gap * 12)} more debt or less savings in a year.`
      : `${history}, you brought in about ${whole(dr.income_month_cents)} a month and spent about ${whole(dr.spend_month_cents)}.`;

    const p = h.income.pay, box = $("paydays");
    box.replaceChildren(el("h3", { text: "Next paydays" }));
    if (p) {
      const ul = el("ul");
      for (const nd of p.next_dates) ul.append(el("li", {}, el("span", { text: weekday(nd) }), el("span", { text: money(p.typical_cents) })));
      box.append(ul,
        el("p", { class: "muted small", text: `${p.source}, ${p.cadence.toLowerCase()}, into ${shortAccount(p.account_id)}.` }),
        el("p", { class: "muted small", text: `Salary ${whole(h.income.gross_year_cents)} a year. Take-home about ${whole(p.per_month_cents)} a month from paychecks, plus about ${whole(h.income.other.per_month_cents)} a month from other deposits.` }));
    } else {
      box.append(el("p", { class: "muted small", text: "No current repeating payroll schedule could be verified." }));
    }

    const never = dr.never_paid_off;
    const owing = (h.cards || []).filter(c => c.balance_cents > 0);
    const unknown = owing.filter(c => !c.payoff || c.payoff.status === "unknown rate");
    const payoffNote = [never.length ? never.join(", ") : "",
      unknown.length ? `Payoff unknown for ${unknown.map(c => c.name).join(", ")}; confirm the rate and payment.` : ""].filter(Boolean).join(" ") ||
      (owing.length ? "Every card with a balance has an estimated payoff time." : "No card balances to pay off.");
    const used = h.debt.limits_cents ? Math.round(h.debt.total_cents / h.debt.limits_cents * 100) : null;
    $("hero-tiles").replaceChildren(
      mini("Card debt", whole(dr.debt_cents), used != null ? `${used}% of your card limits` : "", used >= 90 ? "critical" : used >= 50 ? "serious" : null),
      mini("Interest", `${whole(dr.interest_month_cents)} a month`, `${whole(h.debt.interest_fees_12m_cents)} in interest and fees this year`),
      mini("Cash in the bank", whole(dr.cash_cents), dr.spend_month_cents ? `About ${(dr.cash_cents / dr.spend_month_cents).toFixed(1)} months of spending` : ""),
      mini("Due in the next 14 days", whole(dr.due_14_days_cents), "Card payments and bills from bank accounts"),
      mini("Never paid off at today's payments", String(never.length), payoffNote, never.length ? "critical" : unknown.length ? "warning" : "ok"));

    const net = h.monthly.map((m, i) => monthPoint(m, i, m.net_cents, { detail: `came in ${money(m.income_cents)}, spent ${money(m.spend_cents)}` }));
    window.Charts.diverging($("net-chart"), net);
    window.Charts.table($("net-table"), ["Month", "Came in", "Spent", "Difference"],
      h.monthly.map((m, i) => [net[i].longLabel, money(m.income_cents), money(m.spend_cents), (m.net_cents < 0 ? "−" : "+") + money(Math.abs(m.net_cents))]), [1, 2, 3]);
  }

  // ---------- today: greeting, quick actions
  const LEVEL_WORD = { critical: "Urgent", serious: "Important", warning: "Soon", ok: "OK" };
  const GROUPS = [["interest", "Lower your interest"], ["spending", "Cut subscriptions and spending"]];
  const nickname = id => ((state.data.health && state.data.health.nicknames[id]) || accountName(id));
  const cap = s => s.charAt(0).toUpperCase() + s.slice(1);

  function linkBtn(cls, label, url) {
    const sameTab = url.startsWith("#") || url.startsWith("tel:");   // tel: hands the number to your phone or FaceTime
    return el("a", { class: cls, text: sameTab ? label : label + " ↗",
      attrs: sameTab ? { href: url } : { href: url, target: "_blank", rel: "noopener noreferrer" } });
  }

  function dueText(s) {
    const d = parseDate(s), t = new Date();
    t.setHours(0, 0, 0, 0);
    const days = Math.round((d - t) / 86400000);
    return days <= 0 ? "Due today" : days === 1 ? "Due tomorrow" : `Due by ${weekday(s)}`;
  }

  const act = (a, status) => post("/api/action", { id: a.id, status, title: a.title, transfer: a.transfer || null });

  function actionCard(a, compact) {
    const btns = el("div", { class: "act-btns" });
    (a.links || (a.link ? [a.link] : [])).forEach((l, i) => btns.append(linkBtn(i ? "btn" : "btn primary", l.label, l.url)));
    const doneLabel = a.done_label || { transfer: "I moved it", decide: "Keep it", habit: "Got it", call: "Calls done", cancel: "I cancelled it" }[a.kind] || "Done";
    if (a.kind === "cancel") btns.append(el("button", { class: "btn", text: doneLabel, attrs: { type: "button" },
      on: { click: () => decide(a.id.slice("cancel:".length), "canceled") } }));
    else if (a.kind !== "review") btns.append(el("button", { class: "btn", text: doneLabel, attrs: { type: "button" }, on: { click: () => act(a, "done") } }));
    if (a.kind !== "habit") btns.append(el("button", { class: "btn quiet", text: "Later", attrs: { type: "button", title: "Hide until tomorrow" },
      on: { click: () => act(a, "later") } }));
    return el("article", { class: "action lvl-" + a.level + (compact ? " compact" : "") },
      el("div", { class: "act-main" },
        compact ? null : el("div", { class: "act-top" }, statusBadge(a.level, LEVEL_WORD[a.level]), a.due ? el("span", { class: "due", text: dueText(a.due) }) : null),
        el("h3", { class: "act-title", text: a.title }),
        el("p", { class: "act-why", text: a.why }),
        a.detail ? el("p", { class: "act-detail", text: a.detail }) : null,
        compact && a.due ? el("p", { class: "act-detail", text: dueText(a.due) }) : null),
      btns);
  }

  function renderToday() {
    const h = state.data.health, acts = h.actions || [];
    const warnings = financialWarnings();
    const hr = new Date().getHours();
    const partOfDay = hr < 12 ? "morning" : hr < 18 ? "afternoon" : "evening";
    $("greet").textContent = h.first_name ? `Good ${partOfDay}, ${h.first_name}.` : `Good ${partOfDay}.`;   // "first_name" in config/profile.json is optional
    const now = acts.filter(a => a.group === "now");
    // a paycheck the bank already counts in the balance isn't the next one to wait for
    const counted = new Set(h.bills.events.filter(e => e.kind === "pay" && e.in_balance).map(e => e.date));
    const p = h.income.pay, nextPay = p && p.next_dates.find(d => !counted.has(d));
    $("greet-sub").textContent = (now.length ? `${now.length} thing${now.length > 1 ? "s" : ""} to do now.` :
      warnings.length ? "Review the data warnings before relying on today's forecast." : "Nothing urgent right now.") +
      (counted.size ? " This week's paycheck is already in your balance." : "") +
      (nextPay ? ` Next paycheck ${weekday(nextPay)}: +${money(p.typical_cents)}.` : "");
    const list = $("actions"), TOP = 3;
    list.replaceChildren(...(now.length ? (state.todoAll ? now : now.slice(0, TOP)).map(a => actionCard(a))
      : [el("div", { class: "action all-done" }, el("h3", { class: "act-title", text:
        warnings.length ? "No confirmed urgent actions; some financial information is uncertain." : "You're caught up on the urgent things." }))]));
    if (now.length > TOP) list.append(el("button", { class: "btn more-todo", text: state.todoAll ? "Show fewer" : `Show ${now.length - TOP} more`,
      attrs: { type: "button" }, on: { click: () => { state.todoAll = !state.todoAll; renderToday(); } } }));
    for (const [key, title] of GROUPS) {
      const items = acts.filter(a => a.group === key);
      if (!items.length) continue;
      const box = el("details", { class: "act-group" },
        el("summary", {}, el("span", { class: "g-title", text: title }), el("span", { class: "g-count", text: `${items.length} step${items.length > 1 ? "s" : ""}` })),
        ...items.map(a => actionCard(a, true)));
      box.open = !!state.groupsOpen[key];
      box.addEventListener("toggle", () => { state.groupsOpen[key] = box.open; });
      list.append(box);
    }
    const gap = h.drowning.gap_month_cents;
    $("actions-foot").replaceChildren(gap > 0 ? `You're spending about ${whole(gap)} a month more than comes in. ` : "",
      el("a", { text: "See money health →", attrs: { href: "#health" } }));
    const hidden = h.actions_hidden || [], box = $("actions-hidden");
    box.hidden = !hidden.length;
    box.open = false;
    box.replaceChildren(el("summary", { text: `${hidden.length} done or put off` }),
      el("ul", {}, ...hidden.map(a => el("li", {}, el("span", { text: `${a.title} (${a.status === "later" ? "later" : "done"})` }),
        el("button", { class: "linklike", text: "Undo", attrs: { type: "button" }, on: { click: () => post("/api/action", { id: a.id, status: "undo" }) } })))));
    renderBankAlert();
    renderAvailable();
    renderHabits();
    renderAccounts();
  }

  // ---------- everyday spending: the habit, straight from the transactions, so spending less shows up by itself
  function renderHabits() {
    const p = state.data.health.projection, hb = p && p.habits, card = $("habit-card");
    card.hidden = !(hb && hb.weeks && hb.weeks.length);
    if (card.hidden) return;
    $("habit-sub").textContent = "Debit card, Cash App and ATM: what leaves your bank accounts without a schedule. Bills and card payments aren't in it.";
    const diff = hb.before_cents == null ? null : hb.recent_cents - hb.before_cents;
    const steady = diff == null || Math.abs(diff) * 10 < Math.max(hb.before_cents, 1);   // within 10%: no real change
    const [level, word] = steady ? ["ok", "Steady"] : diff < 0 ? ["ok", "Coming down"] : ["serious", "Going up"];
    const spend = state.data.health.spend, now = spend && spend.periods[0];
    $("habit-main").replaceChildren(
      el("div", { class: "avail-figure" },
        el("span", { class: "habit-amount", text: whole(hb.usual_cents) }), el("span", { class: "habit-unit", text: "a day" }),
        diff == null ? null : statusBadge(level, word)),
      el("p", { class: "avail-line", text: `Your usual over the last ${hb.weeks_learned} weeks.` + (diff == null ? "" :
        ` The last ${hb.recent_days} days ran ${whole(hb.recent_cents)} a day, ` + (steady ? `about the same as the ${hb.recent_days} days before.`
          : `${whole(Math.abs(diff))} a day ${diff < 0 ? "less" : "more"} than the ${hb.recent_days} days before (${whole(hb.before_cents)}).`)) }),
      el("p", { class: "muted small", text: `Every $10 a day less is ${now ? whole(1000 * now.days) : "$140"} more by payday. ` +
        `${hb.quiet_days} of the last ${hb.quiet_of} days had no everyday spending at all.` }));
    const weeks = hb.weeks.map((w, i) => ({ label: shortDate(w.from), year: "", value: w.cents,
      longLabel: `${shortDate(w.from)} to ${shortDate(w.to)}` + (i === hb.weeks.length - 1 ? " (latest)" : "") }));
    window.Charts.columns($("habit-chart"), weeks, { height: 110, label: "Everyday spending, week by week" });
    $("habit-foot").textContent = `Each bar is one week; a usual week is ${whole(hb.usual_week_cents)}. Biggest pieces in these ${hb.weeks_learned} weeks: ` +
      hb.top.map(t => `${t.name} ${whole(t.cents)}`).join(", ") + ". It updates by itself as your banks report new transactions.";
  }

  // One line on Today when the bank connection needs you; the details and the fix are in Settings.
  function renderBankAlert() {
    const c = state.data.connection, bal = state.data.health.balances, box = $("bank-alert");
    const asOf = bal.as_of_time || (bal.as_of ? bal.as_of + "T00:00:00" : null);
    const hours = asOf ? (Date.now() - new Date(asOf).getTime()) / 36e5 : null;
    const quality = state.data.health.data_quality;
    const problem = !c || !c.available ? "" : !c.connected ? "Your banks aren't connected, so balances only change when you type them in."
      : c.needs_matching ? `${plural(c.needs_matching, "bank account")} from SimpleFIN ${c.needs_matching === 1 ? "needs" : "need"} matching.`
      : c.messages.length ? `SimpleFIN says: ${c.messages[0].msg}`
      : "";
    const warnings = [...(quality && quality.warnings || state.data.health.warnings || []),
      ...(!quality && state.data.health.projection && state.data.health.projection.warnings || [])];
    if (quality && quality.status === "unknown" && !warnings.length) warnings.push("Some financial data is missing or out of date.");
    if (hours != null && hours > 36) warnings.push(`Your bank balances are ${Math.round(hours / 24)} days old.`);
    // The optional global forecast banner already presents these warnings on every tab.
    // Keep this notice focused on bank-connection details without requiring that banner.
    const displayedWarnings = typeof financialWarnings === "function" ? new Set(financialWarnings()) : new Set();
    const messages = [...new Set([problem, ...warnings.filter(warning => !displayedWarnings.has(warning))].filter(Boolean))];
    box.hidden = !messages.length;
    if (messages.length) box.replaceChildren(statusBadge("warning", "Check your data"), el("span", { text: " " + messages.join(" ") + " " }),
      el("button", { class: "linklike", text: "Open Settings", attrs: { type: "button" }, on: { click: () => setTab("settings") } }));
    if ((quality && quality.status === "unknown") || (!quality && warnings.length))
      $("greet-sub").textContent = "Check your financial data before relying on today's figures.";
  }

  function renderSettings() {
    $("settings-data-list").replaceChildren(
      el("li", { text: "Your transactions, balances and choices are files in this folder. Nothing is uploaded anywhere." }),
      el("li", { text: "The only internet connection is the bank sync through SimpleFIN, and only once you connect it. It can read; it can't move money." }),
      el("li", {}, "Statements you download yourself go in the ", code("inbox"), " folder; ", code("python3 fin.py import"), " loads them."),
      el("li", {}, "For a daily check without opening this page: ", code("python3 fin.py sync"), " then ", code("python3 fin.py brief"), "."),
      el("li", {}, "Budget limits, income boxes and your own wording for to-do items are saved in the ", code("config"), " folder."));
  }

  // ---------- budget tab: income sorted the Cashflow Quadrant way (E, S, B, I)
  function renderQuadrants() {
    const q = state.data.health.quadrants;
    if (!q) return;
    const pct = v => `${Math.round(v * 100)}%`, by = Object.fromEntries(q.quadrants.map(x => [x.code, x]));
    $("quad-sub").textContent = `The last ${q.months} months, sorted the Cashflow Quadrant way: E and S on the left, B and I on the right. Sort a source once and it stays sorted.`;
    $("quad-grid").replaceChildren(...["E", "B", "S", "I"].map(code => {
      const x = by[code];
      return el("div", { class: "quad" },
        el("div", { class: "quad-head" }, el("span", { class: "quad-letter", text: code, attrs: { "aria-hidden": "true" } }),
          el("div", {}, el("strong", { text: x.name }), el("span", { class: "muted small", text: x.blurb }))),
        el("div", { class: "quad-total", text: whole(x.total_cents) }),
        el("p", { class: "muted small", text: x.total_cents ? `${pct(x.share)} of your sorted income · about ${whole(x.per_month_cents)} a month` : "Nothing here yet." }),
        el("span", { class: "meter", attrs: { role: "img", "aria-label": `${pct(x.share)} of sorted income` } }, el("span", { attrs: { style: `width:${Math.round(x.share * 100)}%` } })),
        x.sources.length ? el("p", { class: "small quad-sources", text: x.sources.slice(0, 3).map(g => g.name).join(", ") + (x.sources.length > 3 ? `, and ${x.sources.length - 3} more` : "") }) : null);
    }));
    $("quad-sides").replaceChildren(
      el("span", {}, el("strong", { text: `Left side, E + S: ${whole(q.left_cents)} (${pct(q.left_share)}). ` }), "You work for the money. "),
      el("span", {}, el("strong", { text: `Right side, B + I: ${whole(q.right_cents)} (${pct(q.right_share)}). ` }), "A business or your money does the work. "),
      q.unsorted.length ? el("span", { class: "muted", text: `${whole(q.unsorted_cents)} from ${plural(q.unsorted.length, "source")} isn't sorted yet, so it's in neither.` }) : null);

    const rows = [...q.unsorted, ...q.quadrants.flatMap(x => x.sources), ...q.not_income];
    const shown = state.quadAll ? rows : rows.slice(0, Math.max(8, q.unsorted.length > 8 ? 8 : q.unsorted.length + 4));
    const OPTIONS = [["", "Not sorted"], ["E", "E · Employee"], ["S", "S · Self-employed"], ["B", "B · Business owner"], ["I", "I · Investor"], ["X", "Not income"]];
    $("quad-table").replaceChildren(
      el("thead", {}, el("tr", {}, el("th", { text: "Income source" }), el("th", { class: "num", text: `Last ${q.months} months` }), el("th", { text: "Box" }))),
      el("tbody", {}, ...shown.map(g => {
        const sel = el("select", { attrs: { "aria-label": `Box for ${g.name}` } }, ...OPTIONS.map(([v, label]) => el("option", { text: label, attrs: { value: v } })));
        sel.value = g.quadrant || "";
        sel.addEventListener("change", () => post("/api/quadrant", { key: g.key, quadrant: sel.value || null }));
        return el("tr", { class: g.quadrant === "X" ? "dim" : "" },
          el("td", { class: "name-cell" }, el("span", { text: g.name }),
            el("span", { class: "desc", text: `into ${nickname(g.account_id)} · ${g.count} time${g.count === 1 ? "" : "s"}, last ${shortDate(g.last)}` })),
          el("td", { class: "num", text: money(g.total_cents) }),
          el("td", {}, sel, g.suggested ? el("span", { class: "muted small", text: " suggested" }) : null));
      })));
    $("quad-more").replaceChildren(rows.length > shown.length || state.quadAll ? el("button", { class: "btn small", text: state.quadAll ? "Show fewer" : `Show all ${rows.length} sources`,
      attrs: { type: "button" }, on: { click: () => { state.quadAll = !state.quadAll; renderQuadrants(); } } }) : "");
  }

  // ---------- available to spend: what a stretch between paychecks leaves after everything scheduled
  const signedMoney = c => (c < 0 ? "−" : "") + money(Math.abs(c));
  const spanText = p => `${p.current ? "Now" : shortDate(p.from)} to ${shortDate(p.last_day)}`;
  function availLevel(p) {   // none left: critical; under $20 a day: tight; otherwise fine
    return p.available_cents <= 0 ? ["critical", "Nothing left"] : p.per_day_cents < 2000 ? ["serious", "Tight"] : ["ok", "OK"];
  }

  function renderAvailable() {
    const s = state.data.health.spend, card = $("avail-card");
    card.hidden = !(s && s.periods.length);
    if (card.hidden) return;
    const p = s.periods[0], [level, word] = availLevel(p), usual = s.usual_per_day_cents;
    $("avail-sub").textContent = `${spanText(p)}, until your next paycheck${s.next_payday ? ` on ${weekday(s.next_payday)}` : ""}.`;
    $("avail-main").replaceChildren(
      el("div", { class: "avail-figure" },
        el("span", { class: "avail-amount" + (p.available_cents < 0 ? " neg" : ""), text: signedMoney(p.available_cents) }),
        statusBadge(level, word)),
      el("p", { class: "avail-line", text: p.available_cents > 0
        ? `About ${money(p.per_day_cents)} a day for ${p.days} days.` + (usual ? ` You usually spend about ${whole(usual)} a day.` : "")
        : `Scheduled payments${p.reserved_cents ? " and reserved amounts" : ""} leave ${money(-p.available_cents)} uncovered.` + (usual ? ` You usually spend about ${whole(usual)} a day on top.` : "") }),
      el("p", { class: "muted small", text: `${money(p.starts_with_cents)} in your bank accounts` + (p.in_cents ? ` + ${money(p.in_cents)} coming in` : "") +
        ` − ${money(p.out_cents)} scheduled to come out` +
        (p.reserved_cents ? ` − ${money(p.reserved_cents)} reserved for unconfirmed card payments` : "") +
        ". Everyday spending comes out of what's left." }));
    $("avail-next").replaceChildren(...s.periods.slice(1).map(n => el("div", { class: "avail-then" },
      el("span", { class: "muted small", text: `${spanText(n)} (paycheck ${money(n.in_cents)})` }),
      el("strong", { class: n.available_cents < 0 ? "neg" : "", text: n.available_cents < 0 ? `${money(-n.available_cents)} short` : `${money(n.available_cents)} available` }),
      el("span", { class: "muted small", text: n.available_cents > 0 ? `about ${money(n.per_day_cents)} a day` : "before any everyday spending" }),
      n.reserved_cents ? el("span", { class: "muted small", text: `${money(n.reserved_cents)} reserved for unconfirmed card payments` }) : null)));
  }

  // ---------- budget tab: each pay period in full, and a daily limit to try
  function renderSpend() {
    const s = state.data.health.spend;
    if (!s || !s.periods.length) return;
    const usual = s.usual_per_day_cents, limit = Number(state.dayLimit) > 0 ? Math.round(Number(state.dayLimit) * 100) : null;
    $("spend-sub").textContent = "Each stretch between paychecks: the money it starts with, minus scheduled withdrawals and any money reserved for unconfirmed card payments. What's left is for everyday spending.";
    $("periods").replaceChildren(...s.periods.map((p, n) => {
      const [level, word] = availLevel(p);
      const outs = p.items.filter(i => i.amount_cents < 0), ins = p.items.filter(i => i.amount_cents > 0);
      const list = el("details", { class: "period-items" },
        el("summary", { text: `${outs.length} scheduled item${outs.length === 1 ? "" : "s"}, ${money(p.out_cents)}` }),
        el("ul", {}, ...p.items.map(i => el("li", { class: i.amount_cents > 0 ? "in" : "" },
          el("span", { class: "when", text: i.date === s.periods[0].from ? "Today" : shortDate(i.date) }),
          el("span", { class: "what", text: itemName(i) + " · " + nickname(i.account_id) }),
          el("span", { class: "amt", text: (i.amount_cents > 0 ? "+" : "−") + money(Math.abs(i.amount_cents)) })))));
      list.open = !!state.periodOpen[n];
      list.firstChild.addEventListener("click", () => { state.periodOpen[n] = !list.open; });
      const atUsual = p.usual_cents != null ? p.available_cents - p.usual_cents : null;
      const atLimit = limit != null ? p.available_cents - limit * p.days : null;
      return el("div", { class: "period" + (p.available_cents <= 0 ? " risk" : "") },
        el("div", { class: "period-head" }, el("strong", { text: spanText(p) }), el("span", { class: "muted small", text: `${p.days} days` }), statusBadge(level, word)),
        el("div", { class: "period-amount" + (p.available_cents < 0 ? " neg" : ""), text: signedMoney(p.available_cents) }),
        el("p", { class: "muted small", text: p.available_cents > 0 ? `available, about ${money(p.per_day_cents)} a day` : "nothing left for everyday spending" }),
        el("p", { class: "small period-math", text: (p.current ? `${money(p.starts_with_cents)} in your accounts` : `${money(p.in_cents)} ${ins.length > 1 ? "coming in" : "paycheck"}`) +
          (p.current && p.in_cents ? ` + ${money(p.in_cents)} coming in` : "") + ` − ${money(p.out_cents)} scheduled` +
          (p.reserved_cents ? ` − ${money(p.reserved_cents)} reserved for unconfirmed card payments` : "") }),
        list,
        atUsual != null && usual ? el("p", { class: "small period-pace" }, el("span", { class: "muted", text: `At your usual ${whole(usual)} a day: ` }),
          el("strong", { class: atUsual < 0 ? "neg" : "", text: atUsual < 0 ? `${whole(-atUsual)} short` : `${whole(atUsual)} left` })) : null,
        atLimit != null ? el("p", { class: "small period-pace" }, el("span", { class: "muted", text: `At ${whole(limit)} a day: ` }),
          el("strong", { class: atLimit < 0 ? "neg" : "", text: atLimit < 0 ? `${whole(-atLimit)} short` : `${whole(atLimit)} left` })) : null);
    }));
    const input = el("input", { attrs: { type: "number", min: "0", step: "5", inputmode: "decimal", id: "day-limit", placeholder: usual ? String(Math.round(usual / 100)) : "40", value: state.dayLimit } });
    input.addEventListener("change", () => { state.dayLimit = input.value; remember("dayLimit", input.value); renderSpend(); });
    $("limit-tool").replaceChildren(
      el("label", { attrs: { for: "day-limit" } }, el("strong", { text: "Try a daily spending limit" }),
        el("span", { class: "muted small", text: " Type an amount to see how each stretch would end. It changes nothing at your bank." })),
      el("div", { class: "limit-row" }, el("span", { text: "$" }), input, el("span", { class: "muted", text: "a day" }),
        state.dayLimit ? el("button", { class: "linklike", text: "Clear", attrs: { type: "button" }, on: { click: () => { state.dayLimit = ""; remember("dayLimit", ""); renderSpend(); } } }) : null));
  }

  // ---------- budget tab: this month by category against limits you set
  function renderBudget() {
    const b = state.data.health.budget;
    if (!b) return;
    const monthName = parseDate(b.month + "-01").toLocaleDateString("en-US", { month: "long" });
    const other = state.data.health.income.other;
    $("budget-sub").textContent = `${monthName} so far (day ${b.day} of ${b.days_in_month}), cards and bank accounts together. Set a limit for any category and it's tracked here.`;
    const tile = (label, value, sub, neg) => el("div", { class: "mini" }, el("div", { class: "label", text: label }),
      el("div", { class: "value" + (neg ? " neg" : ""), text: value }), el("div", { class: "sub", text: sub }));
    $("budget-eq").replaceChildren(
      tile("Your pay", money(b.income_cents), "a month, take-home"),
      tile("Bills", "−" + money(b.bills_cents), "rent, utilities, phone, insurance"),
      tile("Card payments", "−" + money(b.card_payments_cents), "the payments set up now"),
      tile("Left for everything else", signedMoney(b.room_cents), b.room_cents < 0 ? "short before any spending" : "a month", b.room_cents < 0));
    const history = b.history_days > 0 ? `estimate from ${b.history_days} observed days before this month` : "observed transaction history";
    $("budget-note").textContent = (b.history_days === 0 ? "There is not enough earlier transaction history to estimate usual monthly spending." :
      `You usually spend about ${whole(b.usual_total_cents)} a month on the categories below (${history}).`) +
      (other && other.per_month_cents > 10000 ? ` Other deposits have averaged about ${whole(other.per_month_cents)} a month over the last year; they aren't counted because they don't come on a schedule.` : "");

    const edits = state.budgetEdits;
    const current = r => (r.category in edits ? edits[r.category] : r.limit_cents != null ? String(r.limit_cents / 100) : "");
    const rows = b.rows.map(r => {
      const input = el("input", { attrs: { type: "number", min: "0", step: "10", inputmode: "decimal", value: current(r),
        placeholder: String(Math.round(r.usual_cents / 1000) * 10), "aria-label": `Monthly limit for ${r.category}` } });
      input.addEventListener("input", () => { edits[r.category] = input.value; foot(); });
      const lim = r.limit_cents, over = lim != null && r.left_cents < 0;
      const share = lim ? Math.min(100, Math.round(r.spent_cents / lim * 100)) : 0;
      return el("tr", {},
        el("td", { class: "name-cell" }, el("span", { text: r.category }),
          lim != null ? el("span", { class: "meter" + (over ? " over" : ""), attrs: { role: "img", "aria-label": `${share}% of the limit used` } }, el("span", { attrs: { style: `width:${share}%` } })) : null),
        el("td", { class: "num muted", text: whole(r.usual_cents) }),
        el("td", { class: "num" }, el("span", { class: "limit-cell" }, el("span", { class: "muted", text: "$" }), input)),
        el("td", { class: "num", text: money(r.spent_cents) }),
        el("td", { class: "num" + (over ? " neg" : ""), text: lim == null ? "—" : over ? `Over by ${money(-r.left_cents)}` : `${money(r.left_cents)} left` }));
    });
    $("budget-table").replaceChildren(
      el("thead", {}, el("tr", {}, el("th", { text: "Category" }), el("th", { class: "num", text: "Usual a month" }),
        el("th", { class: "num", text: "Your limit" }), el("th", { class: "num", text: `Spent in ${monthName}` }), el("th", { class: "num", text: "Left" }))),
      el("tbody", {}, ...rows),
      el("tfoot", {}, el("tr", {}, el("td", { text: "All of these" }), el("td", { class: "num muted", text: whole(b.usual_total_cents) }),
        el("td", { class: "num", text: b.limits_set ? money(b.limit_total_cents) : "—" }), el("td", { class: "num", text: money(b.spent_total_cents) }),
        el("td", { class: "num", text: b.limits_set ? signedMoney(b.limit_total_cents - b.rows.filter(r => r.limit_cents != null).reduce((t, r) => t + r.spent_cents, 0)) + " left" : "—" }))));

    function foot() {
      const typed = b.rows.map(r => [r, current(r)]).filter(([, v]) => v !== "" && Number.isFinite(Number(v)) && Number(v) >= 0);
      const total = typed.reduce((t, [, v]) => t + Math.round(Number(v) * 100), 0);
      const dirty = Object.keys(edits).length > 0, gap = total - b.room_cents;
      const save = el("button", { class: "btn primary", text: "Save limits", attrs: { type: "button" } });
      save.disabled = !dirty;
      save.addEventListener("click", () => {
        const limits = {};
        for (const [cat, v] of Object.entries(edits)) limits[cat] = v === "" ? null : Number(v);
        if (Object.values(limits).some(v => v !== null && !(Number.isFinite(v) && v >= 0))) { alert("A limit has to be a number, 0 or more."); return; }
        const submitted = { ...edits };
        post("/api/budget", { limits }, () => {
          for (const [cat, value] of Object.entries(submitted)) if (state.budgetEdits[cat] === value) delete state.budgetEdits[cat];
        });
      });
      $("budget-foot").replaceChildren(
        el("p", { class: "budget-sum" }, typed.length
          ? el("span", {}, `Your limits add up to ${money(total)} a month. `,
              el("strong", { class: gap > 0 ? "neg" : "", text: b.room_cents <= 0 ? `Your pay leaves nothing after bills and card payments, so all of it is over.`
                : gap > 0 ? `That is ${money(gap)} more than the ${money(b.room_cents)} your pay leaves.` : `That fits inside the ${money(b.room_cents)} your pay leaves, with ${money(-gap)} to spare.` }))
          : "No limits yet. Type a monthly amount next to any category, or start from what you usually spend."),
        el("div", { class: "budget-btns" }, save,
          el("button", { class: "btn", text: "Start from my usual", attrs: { type: "button" }, on: { click: () => {
            for (const r of b.rows) if (r.usual_cents >= 1000) edits[r.category] = String(Math.round(r.usual_cents / 1000) * 10);
            renderBudget(); } } }),
          dirty ? el("button", { class: "btn quiet", text: "Undo changes", attrs: { type: "button" }, on: { click: () => { state.budgetEdits = {}; renderBudget(); } } }) : null));
    }
    foot();
  }

  // "Wells Fargo ...1111": the bank and the last four digits, from the account's full name
  function bankLabel(id) {
    const acct = state.data.accounts.find(x => x.id === id) || {}, last4 = (acct.name || "").match(/\b\d{4}\b/);
    return [acct.institution, last4 ? "..." + last4[0] : ""].filter(Boolean).join(" ") || accountName(id);
  }

  // In an account's list a card payment keeps its full name and says it's automatic: "Capital One Spark autopay".
  const itemName = i => i.kind === "card_payment"
    ? i.name.replace(/\s*\.\.\.\d{4}/, "").replace(/ payment$/, "") + " autopay" : calName(i);

  // ---------- bank accounts: each balance, then what is scheduled to come out of it and what that leaves
  function renderAccounts() {
    const h = state.data.health, b = h.bank, card = $("accounts-card");
    card.hidden = !(b && b.accounts.length);
    if (card.hidden) return;
    const payday = b.next_payday, far = state.acctRange === "30" || !payday;
    const span = far ? `in the next ${b.days} days` : `before ${shortDate(payday)}`;
    const signed = c => (c < 0 ? "−" : "") + money(Math.abs(c));
    $("accts-sub").textContent = `${money(b.total_cents)} together in your bank accounts` +
      (h.balances.as_of_time ? `, as of ${fmtWhen(h.balances.as_of_time)}` : h.balances.as_of ? `, as of ${fmtDate(h.balances.as_of)}` : "") + ".";
    const ranges = payday ? [["payday", `Until payday (${shortDate(payday)})`], ["30", `Next ${b.days} days`]] : [];
    $("accts-range").replaceChildren(...ranges.map(([key, label]) => el("button", { class: "chip", text: label,
      attrs: { type: "button", "aria-pressed": String(far ? key === "30" : key === "payday") },
      on: { click: () => { state.acctRange = key; remember("acctRange", key); renderAccounts(); } } })));

    const roomy = window.innerWidth >= 560;   // on a phone only the first account starts open; a tap opens the others
    // investment accounts sit beside the bank accounts as plain tiles: a balance to know about, not money to spend
    const invested = (b.invested || []).map(v => el("div", { class: "acct plain" }, el("div", { class: "acct-head" },
      el("span", { class: "acct-name" }, el("strong", { text: cap(nickname(v.id)) }), el("span", { class: "muted small", text: v.name || "Investments" })),
      el("span", { class: "acct-bal", text: signed(v.balance_cents) }),
      el("span", { class: "acct-line" }, el("span", { text: (v.cash_cents != null ? `${money(v.cash_cents)} of it is cash. ` : "") +
        "Investments: not counted in Available to spend." })))));
    $("accts").replaceChildren(...b.accounts.map((a, n) => {
      const items = far ? a.items : a.items.filter(i => i.before_payday);
      const out = far ? a.out_cents : a.out_before_payday_cents, low = a.low;
      const then = !far && a.items.find(i => i.kind === "pay" && !i.before_payday);
      const head = [
        el("span", { class: "acct-name" }, el("strong", { text: cap(nickname(a.id)) }), el("span", { class: "muted small", text: bankLabel(a.id) })),
        el("span", { class: "acct-bal", text: signed(a.balance_cents) }),
        el("span", { class: "acct-line" },
          el("span", { text: out ? `−${money(out)} scheduled to come out ${span}` : `Nothing scheduled to come out ${span}` }),
          low ? el("span", { class: "risk-tag", text: `Short ${money(-low.balance_after_cents)} on ${shortDate(low.date)}` }) : null)];
      if (!items.length && !then)   // nothing to open: a plain tile
        return el("div", { class: "acct plain" + (low ? " risk" : "") }, el("div", { class: "acct-head" }, ...head));
      const box = el("details", { class: "acct" + (low ? " risk" : "") },
        el("summary", { class: "acct-head" }, ...head),
        items.length ? el("ul", { class: "acct-items" }, ...items.map(i => el("li", { class: (i.amount_cents > 0 ? "in" : "out") + (i.in_balance ? " counted" : "") },
          el("span", { class: "what", text: itemName(i) }),
          el("span", { class: "amt", text: (i.amount_cents > 0 ? "+" : "−") + money(Math.abs(i.amount_cents)) }),
          el("span", { class: "when", text: i.date === b.from ? "Today" : weekday(i.date) }),
          el("span", { class: "bal" + (i.balance_after_cents < 0 ? " neg" : ""), text: i.in_balance ? "in your balance" : `leaves ${signed(i.balance_after_cents)}`,
            title: i.in_balance ? i.note : "" })))) : null,
        then ? el("p", { class: "muted small acct-foot", text: `Then your paycheck: +${money(then.amount_cents)} on ${weekday(then.date)}.` }) : null);
      box.open = a.id in state.acctOpen ? state.acctOpen[a.id] : (roomy || n === 0);
      // remember only what the person opens or closes (a click or Enter on the header), not the starting state
      box.firstChild.addEventListener("click", () => { state.acctOpen[a.id] = !box.open; remember("acctOpen", state.acctOpen); });
      return box;
    }), ...invested);
    const bal = state.data.health.balances;
    $("accts-source").replaceChildren(
      el("span", { text: (bal.source === "SimpleFIN" ? "From your banks through SimpleFIN. " : `You typed these in on ${fmtDate(bal.as_of)}. `) + pendingNote(bal) }),
      el("button", { class: "linklike", text: "Settings", attrs: { type: "button" }, on: { click: () => setTab("settings") } }));
  }

  function renderAgenda() {
    const b = state.data.health.bills, start = parseDate(b.from), rows = [];
    for (let i = 0; i < 7; i++) {
      const d = new Date(start); d.setDate(d.getDate() + i);
      const key = isoDay(d), all = b.events.filter(e => e.date === key), evs = all.filter(e => e.kind !== "due");
      if (!evs.length) continue;
      const risk = all.some(e => e.balance_after_cents != null && e.balance_after_cents < 0);
      rows.push(el("li", {},
        el("span", { class: "when", text: i === 0 ? "Today" : i === 1 ? "Tomorrow" : weekday(key) }),
        el("span", { class: "items" }, ...evs.map(e => el("span", { class: "chip2 " + (e.amount_cents > 0 ? "in" : e.kind === "charge" ? "oncard" : "out") + (e.in_balance ? " counted" : "") },
          el("b", { text: (e.amount_cents > 0 ? "+" : "−") + whole(Math.abs(e.amount_cents)) }), " " + calName(e) + (e.in_balance ? " (already in your balance)" : "")))),
        risk ? el("span", { class: "risk-tag", text: "Overdraft risk" }) : null));
    }
    $("agenda").replaceChildren(...(rows.length ? rows : [el("li", { class: "muted", text: "Nothing expected in the next 7 days." })]));
  }

  // An available balance counts money the bank still shows as pending; say so when it's a real amount.
  function pendingNote(bal) {
    const parts = Object.entries(bal.pending_cents || {}).filter(([, c]) => Math.abs(c) >= 5000)
      .map(([id, c]) => `${nickname(id)} ${c > 0 ? "+" : "−"}${whole(Math.abs(c))}`);
    return parts.length ? `These are available balances, so they already count money still pending at the bank: ${parts.join(", ")}. ` : "";
  }

  function renderBalances() {
    const h = state.data.health, box = $("balances");
    const entries = Object.entries(h.balances.accounts || {}).filter(([id]) => (state.data.accounts.find(a => a.id === id) || {}).type === "bank");
    if (!entries.length) {   // no bank account with a balance yet: say where the numbers will come from
      $("balances-sub").replaceChildren("Your bank balances show up here after the first bank sync. If you import CSV files instead, type each bank account's balance into ",
        code("config/balances.json"), ".");
      box.replaceChildren();
      return;
    }
    $("balances-sub").textContent = (h.balances.source === "SimpleFIN" ? `These came from your banks through SimpleFIN, as of ${fmtWhen(h.balances.as_of_time)}. `
      : `You typed these in on ${fmtDate(h.balances.as_of)}. `) + "Type new numbers if the bank's are behind. The next bank sync replaces them.";
    const form = el("form", { class: "bal-form" });
    for (const [id, v] of entries) {
      const input = el("input", { attrs: { type: "number", step: "0.01", name: id,
        value: id in state.balanceEdits ? state.balanceEdits[id] : Number(v).toFixed(2), inputmode: "decimal" } });
      input.addEventListener("input", () => { state.balanceEdits[id] = input.value; });
      form.append(el("label", {}, cap(nickname(id)), input));
    }
    form.append(el("button", { class: "btn primary", text: "Save balances", attrs: { type: "submit" } }));
    form.addEventListener("submit", ev => {
      ev.preventDefault();
      const accounts = {};
      for (const [id] of entries) { const raw = form.elements[id].value; if (raw !== "" && Number.isFinite(Number(raw))) accounts[id] = Number(raw); }
      if (Object.keys(accounts).length) {
        const submitted = { ...state.balanceEdits };
        post("/api/balances", { accounts }, () => {
          for (const [id, value] of Object.entries(submitted)) if (state.balanceEdits[id] === value) delete state.balanceEdits[id];
        });
      }
    });
    box.replaceChildren(form);
  }

  // ---------- bank connection (SimpleFIN)
  async function bankPost(path, body) {
    try {
      const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Finances": "1" }, body: JSON.stringify(body || {}) });
      const data = await res.json().catch(() => ({}));
      return res.ok && data.ok ? data : { error: data.error || "That didn't work. Try again." };
    } catch (e) {
      return { error: "Couldn't reach the dashboard. Is it still running?" };
    }
  }

  const fmtWhen = iso => iso ? new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "never";
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  function bankNote(text, isError) { state.bank.note = text; state.bank.noteIsError = !!isError; }

  async function syncNow(auto) {
    if (state.bank.busy) return;
    state.bank.busy = true; bankNote(""); renderBank();
    const out = await bankPost("/api/sync", auto ? { auto: true } : { force: true });
    state.bank.busy = false;
    if (out.error) bankNote(out.error, true);
    else if (out.skipped) bankNote(auto ? "" : out.reason);
    else if (!out.accounts && out.unmatched) bankNote("");
    else bankNote(`${plural(out.added, "new transaction")} from ${plural(out.accounts, "account")}.`);
    if (!out.error && !out.skipped) await load(); else renderBank();
  }

  function maybeAutoSync() {
    const c = state.data && state.data.connection;
    if (c && c.connected && !c.needs_matching && c.stale && !state.autoSynced) { state.autoSynced = true; syncNow(true); }
  }

  function matchTable(c) {
    const selects = new Map();
    const rows = c.accounts.map(a => {
      const sel = el("select", { attrs: { "aria-label": `Which account is ${a.org} ${a.name}` } },
        el("option", { text: "Don't import", attrs: { value: "skip" } }),
        ...c.choices.map(m => el("option", { text: m.name, attrs: { value: m.id } })));
      sel.value = state.matchEdits[a.id] || a.account || a.suggested || "skip";
      sel.addEventListener("change", () => { state.matchEdits[a.id] = sel.value; });
      selects.set(a.id, sel);
      const bal = a.balance_cents == null ? "—" : (a.balance_cents < 0 ? "−" : "") + money(Math.abs(a.balance_cents));
      return el("tr", {}, el("td", { class: "name-cell" }, el("span", { text: a.name }), el("span", { class: "desc", text: a.org })),
        el("td", { class: "num", text: bal }), el("td", {}, sel));
    });
    const save = el("button", { class: "btn primary", text: state.bank.busy ? "Syncing…" : "Save and sync", attrs: { type: "button" } });
    save.disabled = state.bank.busy;
    save.addEventListener("click", async () => {
      if (state.bank.busy) return;
      const choices = {};
      for (const [id, sel] of selects) choices[id] = sel.value;
      state.bank.busy = true; renderBank();
      const out = await bankPost("/api/match", { choices });
      state.bank.busy = false;
      if (out.error) { bankNote(out.error, true); renderBank(); return; }
      for (const [id, value] of Object.entries(choices)) if (state.matchEdits[id] === value) delete state.matchEdits[id];
      state.bank.manage = false;
      await syncNow(false);
      if (state.bank.noteIsError || !state.data.connection.last_sync) await load();
    });
    return el("div", {},
      el("div", { class: "table-wrap" }, el("table", { class: "data" },
        el("thead", {}, el("tr", {}, el("th", { text: "Account at SimpleFIN" }), el("th", { class: "num", text: "Balance it reports" }), el("th", { text: "Which account is it here?" }))),
        el("tbody", {}, ...rows))),
      el("div", { class: "act-btns bank-actions" }, save,
        state.bank.manage && !c.needs_matching ? el("button", { class: "btn quiet", text: "Close", attrs: { type: "button" }, on: { click: () => { state.bank.manage = false; renderBank(); } } }) : null));
  }

  const setKids = (node, ...kids) => node.replaceChildren(...kids.filter(k => k != null));

  // Bank accounts from SimpleFIN are matched to the accounts listed in config/accounts.json: with none listed there is nothing to pick.
  function accountsHint(c) {
    if (c.choices && c.choices.length) return null;
    return el("p", { class: "bank-msg" }, statusBadge("warning", "First"), " List your accounts in ", code("config/accounts.json"),
      " (the README section \"Set up config/\" shows how), then reload this page. Each bank account is matched to one of them.");
  }

  function renderBank() {
    const c = state.data && state.data.connection, box = $("bank-card");
    if (!c || !c.available) { box.hidden = true; return; }
    box.hidden = false;
    const note = state.bank.note ? el("p", { class: "bank-note" + (state.bank.noteIsError ? " err" : ""), text: state.bank.note, attrs: { role: "status" } }) : null;

    if (!c.connected) {
      const input = el("input", { attrs: { type: "password", autocomplete: "off", spellcheck: "false", placeholder: "Paste the setup token here", "aria-label": "SimpleFIN setup token" } });
      input.value = state.bank.tokenDraft;
      input.addEventListener("input", () => { state.bank.tokenDraft = input.value; });
      const btn = el("button", { class: "btn primary", text: state.bank.busy ? "Connecting…" : "Connect", attrs: { type: "submit" } });
      btn.disabled = state.bank.busy;
      const form = el("form", { class: "bank-form" }, input, btn);
      form.addEventListener("submit", async ev => {
        ev.preventDefault();
        const token = input.value.trim();
        if (!token) { bankNote("Paste the setup token from SimpleFIN first.", true); renderBank(); return; }
        state.bank.tokenDraft = "";  // keep unsent drafts in memory only; clear as soon as it is submitted
        state.bank.busy = true; bankNote(""); renderBank();
        const out = await bankPost("/api/connect", { token });
        state.bank.busy = false;
        if (out.error) { bankNote(out.error, true); renderBank(); return; }
        bankNote(`Connected. SimpleFIN shows ${plural(out.accounts, "account")}. Check the matches, then press Save and sync.`);
        state.bank.manage = true;
        await load();
      });
      setKids(box, 
        el("h2", { text: "Connect your banks" }),
        el("p", { class: "muted", text: "SimpleFIN ($1.50 a month) lets this dashboard read your balances and transactions on its own, about once a day. It can only read. It can't move money." }),
        accountsHint(c),
        el("ol", { class: "bank-steps" },
          el("li", {}, "Create a SimpleFIN account and link each bank there. ", linkBtn("btn small", "Open SimpleFIN", c.bridge_url)),
          el("li", { text: "In SimpleFIN, add a new app connection (call it Finances) and copy the setup token it shows." }),
          el("li", {}, "Paste the token here and nowhere else. Don't paste it into a chat with an AI assistant.", form)),
        el("p", { class: "muted small", text: "Next, this page lists the accounts SimpleFIN found. You match each one to an account of yours and press Save and sync." }),
        note);
      return;
    }

    const warnings = c.messages.map(m => el("p", { class: "bank-msg" }, statusBadge("warning", "SimpleFIN says"), " " + m.msg));
    const needsFix = c.messages.some(m => /^(con|act)\b|^gen\.auth/.test(m.code || ""));
    if (c.needs_matching || state.bank.manage) {
      const really = state.bank.confirmDisconnect;
      setKids(box, 
        el("h2", { text: c.needs_matching ? "Match your bank accounts" : "Bank accounts" }),
        el("p", { class: "muted", text: "Check that each account from SimpleFIN points at the right account here. Anything set to \"Don't import\" is left out." }),
        accountsHint(c),
        matchTable(c), ...warnings, note,
        el("p", { class: "bank-disconnect" },
          really ? el("span", { text: "Disconnect from SimpleFIN on this computer? " }) : null,
          really ? el("button", { class: "linklike", text: "Yes, disconnect", attrs: { type: "button" }, on: { click: async () => {
            const out = await bankPost("/api/disconnect", {});
            if (out.error) { bankNote(out.error, true); renderBank(); return; }
            state.bank.confirmDisconnect = false; state.bank.manage = false;
            bankNote("Disconnected here. To revoke access completely, also remove the Finances app in SimpleFIN."); await load(); } } }) : null,
          really ? " " : null,
          el("button", { class: "linklike", text: really ? "No" : "Disconnect", attrs: { type: "button" },
            on: { click: () => { state.bank.confirmDisconnect = !really; renderBank(); } } })));
      return;
    }

    const matched = c.accounts.filter(a => a.account && a.account !== "skip").length;
    const sync = el("button", { class: "btn", text: state.bank.busy ? "Syncing…" : "Sync now", attrs: { type: "button" }, on: { click: () => syncNow(false) } });
    sync.disabled = state.bank.busy;
    setKids(box, 
      el("div", { class: "bank-row" },
        el("div", {}, el("h3", { text: "Banks connected through SimpleFIN" }),
          el("p", { class: "muted small", text: `${plural(matched, "account")} syncing. ` + (c.last_sync ? `Last synced ${fmtWhen(c.last_sync)}.` : "Not synced yet.") + " It checks on its own when you open this page." })),
        el("div", { class: "act-btns" }, sync,
          el("button", { class: "btn quiet", text: "Manage accounts", attrs: { type: "button" }, on: { click: () => { state.bank.manage = true; renderBank(); } } }))),
      ...warnings, needsFix ? el("p", {}, linkBtn("btn small", "Fix it in SimpleFIN", c.bridge_url)) : null, note);
  }

  // ---------- projected balance: what is scheduled plus everyday spending, day by day
  const signedWhole = c => (c < 0 ? "−" : "") + whole(Math.abs(c));
  // on a phone a day cell is about 45px wide: $5,058 becomes $5.1K
  const tiny = c => (Math.abs(c) >= 100000 ? (c < 0 ? "−$" : "$") + (Math.abs(c) / 100000).toFixed(1).replace(/\.0$/, "") + "K" : signedWhole(c));
  const projName = id => (id === "all" ? "All bank accounts" : cap(nickname(id)));
  function projView() {
    const p = state.data.health.projection;
    if (!p || !p.available) return null;
    if (!p.views[state.projAcct]) state.projAcct = "all";
    return p.views[state.projAcct];
  }

  function renderProjection() {
    const p = state.data.health.projection, v = projView();
    if (!v) return;
    const s = v.summary, days = v.days, last = days[days.length - 1];
    const paydays = new Set(state.data.health.bills.events
      .filter(e => e.kind === "pay" && !e.in_balance && (state.projAcct === "all" || e.account_id === state.projAcct)).map(e => e.date));
    $("proj-sub").textContent = `Where each day ends, through ${shortDate(last.date)}: every expected paycheck, bill and card payment, minus your usual everyday spending.`;
    const moves = id => p.views[id].days.some(d => d.expected_cents !== p.views[id].days[0].expected_cents);
    $("proj-accounts").replaceChildren(...p.order.filter(id => id === "all" || moves(id)).map(id =>
      el("button", { class: "chip", text: projName(id), attrs: { type: "button", "aria-pressed": String(id === state.projAcct) },
        on: { click: () => { state.projAcct = id; renderProjection(); renderCalendar(); } } })));

    let level = "ok", text;
    if (s.below_zero) {
      level = "critical";
      const next = parseDate(s.below_zero); next.setDate(next.getDate() + 1);
      const worst = days.slice(0, 31).reduce((b, d) => (d.expected_cents < b.expected_cents ? d : b));
      text = `On track to drop below $0 on ${weekday(s.below_zero)}${paydays.has(isoDay(next)) ? ", the day before payday" : ""}.` +
        (worst.date > s.below_zero ? ` Lowest in the next 30 days: ${signedWhole(worst.expected_cents)} on ${weekday(worst.date)}.`
          : worst.date < s.below_zero ? ` Before that, the lowest point is ${signedWhole(worst.expected_cents)} on ${weekday(worst.date)}.` : "") +
        (s.low_below_zero && s.low_below_zero < s.below_zero ? ` If spending runs heavy, as early as ${weekday(s.low_below_zero)}.` : "");
    } else if (s.low_below_zero) {
      level = "warning";
      text = `Expected to stay above $0, with a low of ${signedWhole(s.lowest.expected_cents)} on ${weekday(s.lowest.date)}. If spending runs heavy it could drop below $0 on ${weekday(s.low_below_zero)}.`;
    } else {
      text = `Stays above $0 through ${shortDate(last.date)}. Lowest point: ${signedWhole(s.lowest.expected_cents)} on ${weekday(s.lowest.date)}.`;
    }
    if (state.projAcct !== "all") {   // one account on its own can look better than it is: another may need money from it
      const needy = p.order.filter(id => id !== "all" && id !== state.projAcct && p.views[id].summary.below_zero);
      if (needy.length) text += ` Not included: money your ${needy.map(nickname).join(" and ")} account will need. It drops below $0 on ${weekday(p.views[needy[0]].summary.below_zero)}.`;
    }
    $("proj-take").replaceChildren(statusBadge(level, level === "critical" ? "Runs out" : level === "warning" ? "Tight" : "OK"), el("span", { text }));

    const pick = key => {
      const dt = parseDate(key);
      state.calMonth = new Date(dt.getFullYear(), dt.getMonth(), 1);
      state.calDay = key;
      renderCalendar();
      $("day-panel").scrollIntoView({ block: "nearest", behavior: "smooth" });
    };
    const part = (label, c, sign) => (c ? ` · ${label} ${sign}${whole(Math.abs(c))}` : "");
    window.Charts.projection($("proj-chart"), days.map(d => ({
      date: d.date, day: parseDate(d.date), label: weekday(d.date), expected: d.expected_cents, low: d.low_cents, payday: paydays.has(d.date),
      detail: `if spending runs heavy ${signedWhole(d.low_cents)}` + part("scheduled", d.scheduled_cents, d.scheduled_cents > 0 ? "+" : "−") + part("everyday", d.everyday_cents, "−"),
    })), { label: `Projected balance by day, ${projName(state.projAcct)}`, onPick: pick });
    window.Charts.table($("proj-table"), ["Day", "Scheduled", "Everyday spending", "Expected balance", "If spending runs heavy"],
      days.map(d => [weekday(d.date), d.scheduled_cents ? (d.scheduled_cents > 0 ? "+" : "−") + money(Math.abs(d.scheduled_cents)) : "",
        d.everyday_cents ? "−" + money(d.everyday_cents) : "", signedWhole(d.expected_cents), signedWhole(d.low_cents)]), [1, 2, 3, 4]);
    $("proj-legend").replaceChildren(
      el("span", { class: "k-line", text: "Expected balance" }),
      el("span", { class: "k-band", text: "If spending runs heavy (4 stretches in 5 were lighter)" }),
      el("span", { class: "k-pay", text: "Payday" }),
      days.some(d => d.low_cents < 0) ? el("span", { class: "k-zero", text: "Below $0" }) : null);

    const DAYS = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"];
    const peak = v.by_weekday.indexOf(Math.max(...v.by_weekday));
    const top = v.top.slice(0, 3).map(t => `${t.name} ${whole(t.cents)}`).join(", ");
    $("proj-note").textContent = (v.per_day_cents
      ? `Everyday spending is learned from ${shortDate(p.learned_from)} to ${shortDate(p.learned_to)}: about ${whole(v.per_day_cents)} a day, most on ${DAYS[peak]}` +
        (peak === 0 ? " (weekend purchases post on Monday)" : "") + (top ? `. Biggest pieces: ${top}` : "") + ". "
      : "This account has almost no everyday spending, so only scheduled items move it. ") +
      (v.topups ? `Not counted: money you move in yourself (${v.topups} transfer${v.topups === 1 ? "" : "s"}, ${whole(v.topups_cents)} in those ${p.weeks} weeks)` : "Not counted: money you move in yourself") +
      (v.other_in_cents && !v.inflow_per_day_cents ? `, or one-off deposits (${whole(v.other_in_cents)} in ${v.other_in_weeks} of ${p.weeks} weeks)` : "") + ". " +
      (v.miss_14_cents ? `Over two weeks, everyday spending has usually landed within ${whole(v.miss_14_cents)} of typical. ` : "") +
      `Starts from your balances on ${shortDate(p.as_of)}.`;
  }

  // ---------- calendar: expected income and recurring expenses, by day
  const CAL_KIND = { pay: "Expected income", transfer: "Already done", card_payment: "Card payment", bill: "Bill from a bank account", charge: "Charged to a card", due: "Problem" };
  function calName(e) {
    let n = e.name.replace(/\s*\.\.\.\d{4}/, "").replace(/\s*·\s*\$[\d,.]+/, "").replace(" (estimated)", "");
    if (e.kind === "card_payment") n = "Pay " + n.replace(" payment", "").replace("Capital One ", "").replace(" Business", "");
    if (e.kind === "pay") n = "Paycheck";
    return n;
  }

  function renderCalendar() {
    const b = state.data.health.bills;
    const today = parseDate(b.from), last = parseDate(b.to);
    const firstMonth = new Date(today.getFullYear(), today.getMonth(), 1);
    if (!state.calMonth || state.calMonth < firstMonth) state.calMonth = firstMonth;
    const m0 = state.calMonth, m1 = new Date(m0.getFullYear(), m0.getMonth() + 1, 1);
    $("cal-title").textContent = m0.toLocaleDateString("en-US", { month: "long", year: "numeric" });
    $("cal-prev").disabled = m0 <= firstMonth;
    $("cal-next").disabled = new Date(m1.getFullYear(), m1.getMonth() + 1, 0) > last; // only months the forecast fully covers

    const byDate = new Map();
    for (const e of b.events) { if (!byDate.has(e.date)) byDate.set(e.date, []); byDate.get(e.date).push(e); }
    state.calByDate = byDate;
    const view = projView(), proj = new Map(view ? view.days.map(d => [d.date, d]) : []);
    const lowLine = view ? state.data.health.projection.low_cents : 0;
    state.calProj = proj;
    const month = b.events.filter(e => { const d = parseDate(e.date); return d >= m0 && d < m1; });
    const sumOf = f => month.filter(f).reduce((s, e) => s + Math.abs(e.amount_cents), 0);
    $("cal-sum").replaceChildren(
      el("span", { class: "in", text: `+${whole(sumOf(e => e.kind === "pay"))} expected income` }),
      el("span", { text: `−${whole(sumOf(e => e.affects_cash && e.amount_cents < 0 && e.kind !== "transfer"))} bills and card payments` }),
      el("span", { class: "muted", text: `${whole(sumOf(e => e.kind === "charge"))} more charged to cards` }));
    $("cal-legend").replaceChildren(
      el("span", { class: "k-in", text: "Money coming in" }), el("span", { class: "k-out", text: "Bill or card payment (cash)" }),
      el("span", { class: "k-card", text: "Charged to a card" }), el("span", { class: "k-risk", text: "Overdraft risk" }),
      view ? el("span", { class: "k-bal", text: `Projected end-of-day balance (${projName(state.projAcct).toLowerCase()})` }) : null);

    const grid = $("calendar-chart");
    grid.replaceChildren(...["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map(d => el("div", { class: "cal-dow", text: d })));
    const start = new Date(m0); start.setDate(1 - m0.getDay());
    const end = new Date(m1); end.setDate(end.getDate() - 1); end.setDate(end.getDate() + (6 - end.getDay()));
    for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
      const key = isoDay(d), evs = byDate.get(key) || [];
      const outside = d < m0 || d >= m1, past = d < today;
      const pd = proj.get(key), below = !!pd && pd.expected_cents < 0;
      const overdraft = evs.some(e => e.balance_after_cents != null && e.balance_after_cents < 0), risk = overdraft || below;
      const cell = el("button", { class: "cal-day" + (outside ? " out" : "") + (past ? " past" : "") + (key === b.from ? " today" : "") + (risk ? " risk" : "") + (key === state.calDay ? " picked" : ""),
        attrs: { type: "button", "aria-label": `${weekday(key)}: ${evs.length} items${overdraft ? ", overdraft risk" : ""}${pd ? `, projected balance ${signedWhole(pd.expected_cents)}` : ""}` },
        on: { click: () => showDay(key) } });
      cell.append(el("div", { class: "dnum" }, el("span", { text: String(d.getDate()) }),
        risk ? el("span", { class: "risk-tag", text: overdraft ? "Overdraft risk" : "Below $0" }) : null));
      const shown = evs.filter(e => e.kind !== "due").sort((a, b2) => (b2.amount_cents > 0) - (a.amount_cents > 0) || a.amount_cents - b2.amount_cents);
      for (const e of shown.slice(0, 3)) {
        const cls = (e.amount_cents > 0 ? "in" : e.kind === "charge" ? "oncard" : "out") + (e.in_balance ? " counted" : "");
        cell.append(el("div", { class: "cal-line " + cls, title: e.in_balance ? "Already in your available balance" : "" },
          el("span", { class: "amt", text: (e.amount_cents > 0 ? "+" : "−") + whole(Math.abs(e.amount_cents)) }),
          el("span", { class: "what", text: calName(e) })));
      }
      if (shown.length > 3) cell.append(el("div", { class: "cal-more", text: `+${shown.length - 3} more` }));
      if (evs.some(e => e.kind === "due")) cell.append(el("div", { class: "cal-line warn", text: "Payment problem" }));
      if (pd) cell.append(el("div", { class: "cal-bal " + (below ? "neg" : pd.low_cents < 0 || pd.expected_cents < lowLine ? "tight" : "fine"),
        title: "Projected end-of-day balance" }, el("span", { class: "dot" }),
        el("span", { text: window.innerWidth < 700 ? tiny(pd.expected_cents) : signedWhole(pd.expected_cents) })));
      grid.append(cell);
    }
    if (state.calDay && (byDate.has(state.calDay) || proj.has(state.calDay))) showDay(state.calDay, true); else $("day-panel").hidden = true;
  }

  function showDay(key, keep) {
    const panel = $("day-panel"), evs = (state.calByDate.get(key) || []), pd = state.calProj.get(key);
    if (!keep && state.calDay === key && !panel.hidden) { panel.hidden = true; state.calDay = null; renderCalendar(); return; }
    const changed = state.calDay !== key;
    state.calDay = key;
    if (changed && !keep) { renderCalendar(); return; }
    panel.hidden = false;
    const sum = f => evs.filter(f).reduce((s, e) => s + Math.abs(e.amount_cents), 0);
    const inSum = sum(e => e.amount_cents > 0 && e.kind !== "transfer"), outSum = sum(e => e.amount_cents < 0 && e.kind !== "transfer");
    const rows = evs.map(e => {
      const bal = e.balance_after_cents, ctl = el("span", { class: "ctl" });
      const open = e.stream_key && !e.is_bill && e.status === "review";
      if (open) ctl.append(
        el("button", { class: "btn small", text: "Keep", attrs: { type: "button" }, on: { click: () => decide(e.stream_key, "keep") } }),
        el("button", { class: "btn small", text: "Cancel it", attrs: { type: "button" }, on: { click: () => decide(e.stream_key, "cancel") } }));
      else if (e.stream_key && e.status !== "review") ctl.append(statusBadge(e.status === "cancel" ? "serious" : "ok", e.status === "cancel" ? "To cancel" : "Keeping"));
      const sub = ` · ${CAL_KIND[e.kind]} · ${shortAccount(e.account_id)}` + (e.varies ? " · amount varies" : "") +
        (open ? " · not reviewed yet" : "") + (e.note && (e.kind === "due" || e.kind === "transfer" || e.in_balance) ? " · " + e.note : "");
      return el("li", { class: e.amount_cents > 0 ? "in" : "" },
        el("span", { class: "what" }, el("strong", { text: calName(e) }), el("span", { class: "muted small", text: sub })),
        ctl,
        el("span", { class: "amt", text: e.kind === "due" ? "" : (e.amount_cents > 0 ? "+" : "−") + money(Math.abs(e.amount_cents)) }),
        el("span", { class: "bal" + (bal != null && bal < 0 ? " neg" : ""), text: bal != null ? `${e.in_balance ? "balance stays" : "leaves"} ${bal < 0 ? "−" : ""}${money(Math.abs(bal))}` : "" }));
    });
    panel.replaceChildren(
      el("div", { class: "day-head" },
        el("div", {}, el("h3", { text: parseDate(key).toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" }) }),
          evs.length ? el("p", { class: "muted small", text: `Coming in +${money(inSum)} · Going out −${money(outSum)}` }) : null),
        el("button", { class: "ghost", text: "Close", attrs: { type: "button" }, on: { click: () => { panel.hidden = true; state.calDay = null; renderCalendar(); } } })),
      pd ? el("p", { class: "day-proj" }, el("strong", { text: `Projected end of day: ${signedWhole(pd.expected_cents)}` }),
        el("span", { class: "muted", text: ` · if spending runs heavy ${signedWhole(pd.low_cents)} · ${projName(state.projAcct).toLowerCase()}` +
          (pd.everyday_cents ? ` · includes about ${whole(pd.everyday_cents)} of everyday spending` : "") })) : null,
      evs.length ? el("ul", {}, ...rows) : el("p", { class: "muted", text: "Nothing scheduled this day." }));
  }

  function payoffText(x) {
    const p = x.payoff || {};
    if (p.status === "paid") return "Paid off";
    if (p.status === "unknown rate") return "Rate unknown";
    if (p.status === "no payment") return "Never: no payment set up";
    if (p.status === "never") return "Never: payment doesn't cover interest";
    const y = Math.floor(p.months / 12), m = p.months % 12;
    return `${y ? y + " yr " : ""}${m ? m + " mo" : ""}, ${whole(p.interest_cents)} interest`;
  }

  function renderCards() {
    const h = state.data.health;
    const asOf = h.cards.map(x => x.as_of).filter(Boolean).sort().pop();
    $("cards-note").textContent = `Copied from each bank's website${asOf ? " on " + fmtDate(asOf) : ""}, most expensive debt first. ` +
      `${whole(h.debt.total_cents)} owed in total, costing about ${whole(h.debt.monthly_interest_cents)} a month in interest. ` +
      "Payoff assumes today's autopay (or the minimum) every month and no new charges.";
    const head = el("thead", {}, el("tr", {}, ...[["Card"], ["Owed", "num"], ["Limit used"], ["Interest rate", "num"], ["Interest / month", "num"],
      ["Due", "num"], ["Minimum", "num"], ["Autopay"], ["Payoff at today's payment"], ["Flags"]].map(([t, cl]) => el("th", { text: t, class: cl || "" }))));
    const tb = el("tbody");
    for (const x of h.cards) {
      const used = el("td");
      if (x.utilization != null) {
        const m = el("span", { class: "meter" + (x.utilization >= 0.9 ? " hot" : "") }, el("span"));
        m.firstChild.style.width = Math.min(100, x.utilization * 100).toFixed(0) + "%";
        used.append(m, el("span", { text: `${Math.round(x.utilization * 100)}% of ${whole(x.limit_cents)}` }));
      } else used.textContent = "—";
      const apr = x.apr == null ? "—" : `${x.apr}%${x.apr_estimated ? " (est.)" : ""}`;
      const auto = x.autopay_cents == null ? "None set up"
        : x.autopay_cents === 0 ? "Pays statement balance"
        : `${money(x.autopay_cents)}${x.autopay_date ? " on " + shortDate(x.autopay_date) : ""}${x.pay_from ? " from " + shortAccount(x.pay_from) : ""}`;
      const pay = el("td", { class: "small", text: payoffText(x) });
      if (x.payoff && (x.payoff.status === "never" || x.payoff.status === "no payment")) pay.classList.add("neg");
      tb.append(el("tr", {},
        el("td", { class: "name-cell", text: x.name }),
        el("td", { class: "num", text: money(x.balance_cents) }), used,
        el("td", { class: "num", text: apr }),
        el("td", { class: "num", text: x.monthly_interest_cents ? money(x.monthly_interest_cents) : "—" }),
        el("td", { class: "num", text: x.due_date ? fmtDate(x.due_date) : "—" }),
        el("td", { class: "num", text: x.minimum_cents ? money(x.minimum_cents) : "—" }),
        el("td", { class: "small", text: auto }), pay,
        el("td", {}, ...x.flags.map(f => statusBadge(f.level, f.text)))));
    }
    $("cards-table").replaceChildren(head, tb);

    const ci = h.cards.filter(x => x.monthly_interest_cents > 0).sort((a, b) => b.monthly_interest_cents - a.monthly_interest_cents);
    window.Charts.bars($("cardint-chart"), ci.map(x => ({ name: x.name, value: x.monthly_interest_cents })), { of: "monthly interest" });
    window.Charts.table($("cardint-table"), ["Card", "Interest a month"], ci.map(x => [x.name, money(x.monthly_interest_cents)]), [1]);
    const fm = h.monthly.map((m, i) => monthPoint(m, i, m.interest_fees_cents));
    window.Charts.columns($("feesmonth-chart"), fm);
    window.Charts.table($("feesmonth-table"), ["Month", "Interest and fees"], fm.map(m => [m.longLabel, money(m.value)]), [1]);
    renderWhatIf();
  }

  const PRESETS = [["Nonprofit plan ≈8%", 8], ["Very good credit ≈11.8%", 11.84], ["Good credit ≈18.9%", 18.87], ["Fair credit ≈28.2%", 28.21]];
  function renderWhatIf() {
    const h = state.data && state.data.health;
    if (!h) return;
    const amt = $("wi-amount"), apr = $("wi-apr"), months = $("wi-months");
    if (!amt.value) amt.value = Math.round(h.debt.total_cents / 100);
    if (!apr.value) apr.value = 11.84;
    $("whatif-presets").replaceChildren(...PRESETS.map(([label, rate]) => el("button", { class: "chip", text: label,
      attrs: { type: "button", "aria-pressed": String(Number(apr.value) === rate) },
      on: { click: () => { apr.value = rate; renderWhatIf(); } } })));
    const P = Math.max(0, Number(amt.value) * 100), r = Math.max(0, Number(apr.value)) / 1200, n = Number(months.value);
    const pay = r ? P * r / (1 - Math.pow(1 + r, -n)) : P / n;
    const interest = pay * n - P;
    const nowPay = h.cards.reduce((s, x) => s + (x.balance_cents > 0 ? (x.payment_used_cents || 0) : 0), 0);
    $("whatif-out").replaceChildren(
      mini("Monthly payment", money(Math.round(pay)), `Today you send about ${whole(nowPay)} a month to cards`),
      mini("Interest in the first month", money(Math.round(P * r)), `Today: about ${money(h.debt.monthly_interest_cents)} a month`),
      mini(`Total interest over ${n} months`, whole(Math.round(interest)), `Debt-free in ${n} months if nothing new is charged`));
  }

  function renderChecks() {
    const h = state.data.health, c = h.counts;
    $("checks-title").textContent = `Why it says "${h.headline}"`;
    $("health-counts").textContent = `${c.critical} critical · ${c.serious} serious · ${c.warning} to watch · ${c.ok} OK`;
    $("health-checks").replaceChildren(...h.checks.map(ch => el("div", { class: "check" },
      el("div", { class: "label" }, el("span", { text: ch.label }), statusBadge(ch.level)),
      el("div", { class: "value", text: ch.value }),
      el("div", { class: "detail", text: ch.detail }))));
  }

  function applyToggles() {
    for (const t of ["monthly", "category", "merchant", "account", "net", "cardint", "feesmonth", "calendar", "proj"]) {
      const on = state.tables.has(t), chart = $(t + "-chart"), table = $(t + "-table");
      if (chart) chart.hidden = on;
      if (table) table.hidden = !on;
    }
  }

  function tile(label, value, sub, subClass) {
    return el("div", { class: "tile" }, el("div", { class: "label", text: label }), el("div", { class: "value", text: value }),
      el("div", { class: "sub" + (subClass ? " " + subClass : ""), text: sub }));
  }

  // ---------- recurring
  function badgeList(s) {
    const w = state.data.waste, out = [];
    if (s.price_change && s.price_change.to_cents > s.price_change.from_cents)
      out.push(el("span", { class: "badge serious", text: `Price up ${money(s.price_change.from_cents)} → ${money(s.price_change.to_cents)}` }));
    if (w.two_accounts.includes(s.key)) out.push(el("span", { class: "badge warning", text: "On 2 accounts" }));
    for (const dbl of w.double_charges) if (dbl.merchant_key === s.merchant_key)
      out.push(el("span", { class: "badge critical", text: `Charged ${dbl.times}× on ${shortDate(dbl.date)}` }));
    if (s.variable) out.push(el("span", { class: "badge", text: "Amount varies" }));
    return out;
  }

  // A letter on the company's colour, drawn here: no logo files and nothing fetched from the internet. To use a real
  // logo, save it as dashboard/icons/<the charge's key>.png (or .svg) and it replaces the letter.
  const BRAND = [
    [/netflix/i, "#E50914"], [/spotify/i, "#1DB954"], [/google|youtube/i, "#4285F4"], [/apple|icloud|itunes/i, "#1D1D1F"],
    [/amazon|prime video|blink|audible/i, "#FF9900"], [/microsoft|xbox|linkedin/i, "#0078D4"], [/github/i, "#24292F"],
    [/openai|chatgpt/i, "#10A37F"], [/claude|anthropic/i, "#D97757"], [/uber/i, "#1D1D1F"], [/hulu/i, "#1CE783"], [/disney/i, "#113CCF"],
    [/adobe/i, "#FA0F00"], [/dropbox/i, "#0061FF"], [/godaddy/i, "#1BDBDB"], [/digitalocean/i, "#0080FF"], [/vercel/i, "#1D1D1F"],
    [/paypal/i, "#003087"], [/at&t/i, "#00A8E0"], [/verizon/i, "#CD040B"], [/t-mobile/i, "#E20074"], [/geico/i, "#104293"],
    [/klarna/i, "#FFB3C7"], [/envato/i, "#82B541"], [/capcut|tiktok/i, "#1D1D1F"], [/rent\b/i, "#52514e"],
  ];
  const TILE_HUES = ["#2a78d6", "#1baf7a", "#eb6834", "#7a5cd6", "#c98500", "#d6457a", "#3c8f9e", "#6b7280"];
  const plainName = s => s.name.replace(/\s*·\s*\$[\d,.]+/, "").trim();
  function brandIcon(s) {
    const file = (state.data.icons || []).find(f => [s.key, s.merchant_key].includes(f.replace(/\.[a-z]+$/, "")));
    if (file) return el("img", { class: "brand-icon", attrs: { src: "/icons/" + encodeURIComponent(file), alt: "" } });
    const name = plainName(s).replace(/\s*\(.*\)$/, "").trim() || s.name;
    const hit = BRAND.find(([re]) => re.test(s.name));
    let h = 0;
    for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    const bg = hit ? hit[1] : TILE_HUES[h % TILE_HUES.length];
    const [r, g, b] = [1, 3, 5].map(i => parseInt(bg.slice(i, i + 2), 16) / 255).map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    const words = name.replace(/[^A-Za-z0-9 ]/g, " ").split(/\s+/).filter(Boolean);
    const n = el("span", { class: "brand-icon", text: (words.slice(0, 2).map(w => w[0]).join("") || "?").toUpperCase(), attrs: { "aria-hidden": "true" } });
    n.style.background = bg;
    n.style.color = 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.4 ? "#0b0b0b" : "#ffffff";   // dark letters on a light tile
    return n;
  }

  const PER = { Weekly: "a week", "Every 2 weeks": "every 2 weeks", Monthly: "a month", "Every 2 months": "every 2 months",
    Quarterly: "a quarter", "Twice a year": "twice a year", Yearly: "a year" };

  // One business: what it costs and how often, which account pays, when it charges next, and the buttons that go with it.
  // subCard and subRows draw the same thing two ways.
  function subParts(s) {
    const bill = s.group === "Bills", open = state.expanded.has(s.key);
    // the account it was last charged to; a charge that has moved between cards says so
    const latest = (s.charges[0] || {}).account_id || s.accounts[0];
    const from = cap(nickname(latest)) + (s.accounts.length > 1 ? ` (and ${s.accounts.length - 1} other${s.accounts.length > 2 ? "s" : ""})` : "");
    // when it charges next: the calendar's date when there is one, so both pages agree
    const today = isoDay(new Date()), coming = nextCharge(s.key);
    const when = s.status === "canceled" ? "Cancelled" : s.stopped ? `Last charged ${shortDate(s.last_date)}`
      : s.next_date && s.next_date >= today ? `Next ${weekday(s.next_date)}`
      : s.next_date && (parseDate(today) - parseDate(s.next_date)) / 864e5 <= 6 ? `Due ${shortDate(s.next_date)}, not posted yet`
      : coming ? `Next ${weekday(coming)}` : `Last ${shortDate(s.last_date)}`;
    const act = (label, status, cls) => el("button", { class: "btn small" + (cls ? " " + cls : ""), text: label, attrs: { type: "button" },
      on: { click: () => { if (status === "cancel") state.expanded.add(s.key); decide(s.key, status); } } });
    const g = s.cancel || {}, btns = el("div", { class: "sub-btns" });
    if (s.status === "cancel") btns.append(...[g.url ? linkBtn("btn small primary", "How to cancel", g.url) : null, act("I cancelled it", "canceled"), act("Keep it", "keep", "quiet")].filter(Boolean));
    else if (s.status === "canceled") btns.append(act("Undo", "review", "quiet"));
    else if (s.status === "keep") btns.append(act("Cancel it", "cancel", "quiet"));
    else if (!bill || s.possible) btns.append(act("Keep", "keep"), act("Cancel it", "cancel"));
    btns.append(el("button", { class: "linklike", text: open ? "Hide details" : "Details", attrs: { type: "button", "aria-expanded": String(open) },
      on: { click: () => { open ? state.expanded.delete(s.key) : state.expanded.add(s.key); renderSubs(); } } }));
    const more = !open ? null : el("div", { class: "sub-more" },
      g.how ? el("p", {}, el("strong", { text: bill ? "About this bill: " : g.type === "usage" ? "How to stop it: " : "How to cancel: " }), g.how) : null,
      el("p", { class: "howto-links" },
        g.url && s.status !== "cancel" ? linkBtn("btn small", bill ? "Open" : "Open the cancel page", g.url) : null,
        g.paypal_url && g.paypal_url !== g.url ? linkBtn("btn small", "PayPal automatic payments", g.paypal_url) : null),
      el("p", { class: "muted small", text: `${whole(s.per_year_cents)} a year at this rate. Charged ${s.count} time${s.count === 1 ? "" : "s"} since ${shortDate(s.first_date)}.` }),
      el("ul", {}, ...s.charges.slice(0, 6).map(c => el("li", { text: `${fmtDate(c.date)} · ${money(c.amount_cents)} · ${cap(nickname(c.account_id))}` }))),
      el("button", { class: "linklike", text: s.status === "ignore" ? "Count it again" : "This isn't a recurring charge", attrs: { type: "button" },
        on: { click: () => decide(s.key, s.status === "ignore" ? "review" : "ignore") } }));
    return { from, when, btns, more, dim: s.status === "canceled" || s.stopped,
      amount: (s.variable ? "~" : "") + money(s.typical_cents), per: PER[s.cadence] || s.cadence.toLowerCase() };
  }

  function subCard(s) {
    const p = subParts(s);
    return el("article", { class: "sub-card" + (p.dim ? " dim" : "") },
      el("div", { class: "sub-top" }, brandIcon(s),
        el("div", { class: "sub-name" }, el("strong", { text: plainName(s) }), el("span", { class: "muted small", text: `From ${p.from}` })),
        el("div", { class: "sub-amount" }, el("strong", { text: p.amount }), el("span", { class: "muted small", text: p.per }))),
      el("div", { class: "sub-when" }, el("span", { text: p.when }), ...badgeList(s)),
      p.btns, p.more);
  }

  function subRows(s) {
    const p = subParts(s);
    return [el("tr", { class: p.dim ? "dim" : "" },
      el("td", { class: "name-cell" }, el("span", { class: "sub-cell" }, brandIcon(s), el("span", {}, el("span", { text: plainName(s) }), ...badgeList(s)))),
      el("td", { class: "num" }, el("span", { text: p.amount }), el("span", { class: "desc", text: p.per })),
      el("td", { class: "num", text: s.possible ? "—" : money(s.per_month_cents) }),
      el("td", { text: p.from }), el("td", { text: p.when }), el("td", {}, p.btns)),
      p.more ? el("tr", { class: "history" }, el("td", { attrs: { colspan: "6" } }, p.more)) : null].filter(Boolean);
  }

  // Cards or a table: the same charges in the same order, whichever is easier to read today.
  function subList(list, order) {
    const sorted = [...list].sort(order);
    if (state.subsView !== "table") return el("div", { class: "sub-grid" }, ...sorted.map(subCard));
    return el("div", { class: "table-wrap" }, el("table", { class: "data subs-table" },
      el("thead", {}, el("tr", {}, el("th", { text: "Charge" }), el("th", { class: "num", text: "Amount" }), el("th", { class: "num", text: "A month" }),
        el("th", { text: "From" }), el("th", { text: "When" }), el("th", { text: "" }))),
      el("tbody", {}, ...sorted.flatMap(subRows))));
  }

  function nextCharge(key) {
    const h = state.data.health;
    if (!h) return null;
    if (!state.nextByStream || state.nextByStream.for !== state.data) {     // built once per load: the first coming event of each charge
      const m = new Map();
      for (const e of h.bills.events) if (e.stream_key && !m.has(e.stream_key)) m.set(e.stream_key, e.date);
      state.nextByStream = { for: state.data, map: m };
    }
    return state.nextByStream.map.get(key) || null;
  }

  function renderSubs() {
    const all = state.data.recurring, sum = list => list.reduce((t, s) => t + s.per_month_cents, 0);
    const live = all.filter(s => !s.stopped && !s.possible && s.status !== "ignore");
    const subs = live.filter(s => s.group !== "Bills"), bills = live.filter(s => s.group === "Bills" && s.status !== "canceled");
    // a loan that is paid off is "cancelled" too, but it isn't a subscription you saved on: it stays out of the headline
    const paying = subs.filter(s => s.status !== "canceled"), cancelled = subs.filter(s => s.status === "canceled");
    const toCancel = subs.filter(s => s.status === "cancel"), undecided = subs.filter(s => s.status === "review"), keeping = subs.filter(s => s.status === "keep");
    $("subs-sub").textContent = `You pay ${whole(sum(paying))} a month for ${plural(paying.length, "subscription")}` +
      (bills.length ? `, plus ${whole(sum(bills))} a month in bills.` : ".") +
      (cancelled.length ? ` You've cancelled ${cancelled.length}, which saves ${whole(sum(cancelled))} a month.` : "") +
      (toCancel.length ? ` ${toCancel.length} more ${toCancel.length === 1 ? "is" : "are"} marked to cancel and keep charging until you do.` : "");
    $("subs-view").replaceChildren(...[["cards", "Cards"], ["table", "Table"]].map(([key, label]) => el("button", { class: "chip", text: label,
      attrs: { type: "button", "aria-pressed": String((state.subsView === "table") === (key === "table")) },
      on: { click: () => { state.subsView = key; remember("subsView", key); renderSubs(); } } })));
    const stat = (label, value, sub, cls) => el("div", { class: "mini" }, el("div", { class: "label", text: label }),
      el("div", { class: "value" + (cls ? " " + cls : ""), text: value }), el("div", { class: "sub", text: sub }));
    $("subs-stats").replaceChildren(
      stat("Paying now", whole(sum(paying)), `a month · ${plural(paying.length, "subscription")}`),
      stat("Still to cancel", whole(sum(toCancel)), toCancel.length ? `a month · ${toCancel.length} marked, not done yet` : "nothing waiting"),
      stat("Cancelled", whole(sum(cancelled)), cancelled.length ? `a month saved · ${cancelled.length} done` : "nothing yet", cancelled.length ? "good" : ""),
      stat("Bills", whole(sum(bills)), `a month · ${plural(bills.length, "bill")}`));

    const soonest = (a, b) => (a.next_date || "9999").localeCompare(b.next_date || "9999"), biggest = (a, b) => b.per_month_cents - a.per_month_cents;
    const group = (title, note, list, order) => !list.length ? null : el("section", { class: "sub-group" },
      el("div", { class: "sub-group-head" }, el("h3", { text: title }), el("span", { class: "muted", text: `${list.length} · ${whole(sum(list))} a month` })),
      note ? el("p", { class: "muted small", text: note }) : null,
      subList(list, order));
    const folded = (id, title, note, list) => {
      if (!list.length) return null;
      const box = el("details", { class: "more-list" }, el("summary", { text: `${title} (${list.length})` }),
        el("p", { class: "muted small", text: note }), subList(list, biggest));
      box.open = state.listsOpen.has(id);
      box.firstChild.addEventListener("click", () => { box.open ? state.listsOpen.delete(id) : state.listsOpen.add(id); });
      return box;
    };
    $("subs-groups").replaceChildren(...[
      group("Cancel these", "You marked them to cancel. They keep charging until you cancel with the company; soonest charge first.", toCancel, soonest),
      group("Decide", "Keep or cancel?", undecided, biggest),
      group("Keeping", "", keeping, biggest),
      group("Bills", "Rent, utilities, phone and insurance. Here so you can see when each one comes out.", bills, biggest),
      folded("canceled", "Cancelled or finished", "Done. They stay here until they stop showing up on a statement.", live.filter(s => s.status === "canceled")),
      folded("once", "Seen once or twice", "Too little history to be sure they repeat. Yearly ones come back around the same date.", all.filter(s => s.possible && s.status !== "ignore" && s.status !== "canceled")),
      folded("stopped", "Stopped charging", "These stopped on the accounts in this folder. If you still use one, it's billed somewhere else.", all.filter(s => s.stopped && s.status !== "ignore")),
      folded("ignored", "Not recurring", "You said these aren't recurring charges. They're left out of the totals.", all.filter(s => s.status === "ignore")),
    ].filter(Boolean));
  }

  // ---------- waste
  function renderWaste() {
    const d = state.data, w = d.waste;
    const byKey = Object.fromEntries(d.recurring.map(s => [s.key, s]));
    const cards = [];
    const card = (level, title, figure, items, note) => {
      const ul = el("ul");
      for (const it of items) ul.append(el("li", {}, el("span", { text: it[0] }), el("span", { class: "num", text: it[1] })));
      cards.push(el("div", { class: "waste-item " + level }, el("h3", { text: title }),
        figure ? el("div", { class: "figure", text: figure }) : null, note ? el("p", { class: "muted small", text: note }) : null, ul));
    };
    for (const s of (d.health ? d.health.waste : [])) {
      card(s.level === "ok" ? "" : s.level, s.title, `${whole(s.total_cents)} in 12 months`,
        s.items.slice(0, 6).map(i => [i.name || accountName(i.account_id), money(i.total_cents)]), s.detail);
    }
    if (w.fees.length && !d.health)
      card("critical", "Fees and interest", whole(w.fees_total_cents),
        w.fees.map(f => [`${f.name} (${f.count}×, ${f.accounts.map(accountName).join(", ")})`, money(f.total_cents)]),
        "Interest appears when a card balance carries over from month to month.");
    if (w.double_charges.length)
      card("critical", "Possible double charges", null,
        w.double_charges.map(x => [`${x.name}, ${fmtDate(x.date)} (${x.times}×)`, money(x.amount_cents)]),
        "The same amount from the same merchant on the same day. If it was a mistake, the card company can dispute it.");
    const ups = w.price_increases.map(k => byKey[k]).filter(Boolean);
    if (ups.length)
      card("serious", "Prices that went up", null,
        ups.map(s => [`${s.name} since ${shortDate(s.price_change.date)}`, `${money(s.price_change.from_cents)} → ${money(s.price_change.to_cents)}`]));
    const two = w.two_accounts.map(k => byKey[k]).filter(Boolean);
    if (two.length)
      card("warning", "Same charge on two accounts", null,
        two.map(s => [`${s.name}: ${s.accounts.map(accountName).join(" and ")}`, money(s.typical_cents)]),
        "Often a second account for the same service.");
    for (const o of w.overlap)
      card("warning", `${o.count} ${o.category} services`, `${money(o.per_month_cents)} a month`,
        o.names.map(n => [n, ""]).slice(0, 8));
    if (w.small.keys.length)
      card("warning", "Small subscriptions add up", `${whole(w.small.per_year_cents)} a year`,
        w.small.keys.map(k => byKey[k]).filter(Boolean).map(s => [s.name, `${money(s.per_month_cents)}/mo`]),
        `${w.small.keys.length} subscriptions under $15 a month.`);
    const maybe = w.possible.map(k => byKey[k]).filter(Boolean);
    if (maybe.length)
      card("", "Maybe yearly", null, maybe.map(s => [`${s.name}, ${fmtDate(s.last_date)}`, money(s.last_cents)]),
        "Seen once. A yearly renewal would come around the same date next year.");
    $("waste").replaceChildren(...(cards.length ? cards : [el("p", { class: "muted", text: "Nothing flagged." })]));
  }

  // ---------- spending
  function inRange(t) {
    if (state.account !== "all" && t.account_id !== state.account) return false;
    if (state.range === "all") return true;
    const end = parseDate(state.data.range.to);
    const start = new Date(end);
    if (state.range === "30d") start.setDate(start.getDate() - 29);
    if (state.range === "3m") start.setMonth(start.getMonth() - 3), start.setDate(start.getDate() + 1);
    if (state.range === "12m") start.setFullYear(start.getFullYear() - 1), start.setDate(start.getDate() + 1);
    return parseDate(t.date) >= start;
  }

  function sumBy(list, keyFn) {
    const m = new Map();
    for (const t of list) m.set(keyFn(t), (m.get(keyFn(t)) || 0) - t.amount_cents);
    return [...m.entries()].filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  }

  function renderSpending() {
    const d = state.data;
    $("range-chips").replaceChildren(...RANGES.map(([v, label]) => el("button", { class: "chip", text: label,
      attrs: { type: "button", "aria-pressed": String(state.range === v) }, on: { click: () => { state.range = v; state.txLimit = 100; renderSpending(); } } })));
    const sel = $("account-filter");
    sel.replaceChildren(el("option", { text: "All accounts", attrs: { value: "all" } }),
      ...d.accounts.map(a => el("option", { text: a.name, attrs: { value: a.id } })));
    sel.value = state.account;

    const txns = d.transactions.filter(inRange);
    const spend = txns.filter(t => t.kind === "spend");
    const total = -spend.reduce((s, t) => s + t.amount_cents, 0);

    // by month, or by week for short ranges (one or two monthly columns say little)
    const weekly = state.range === "30d" || state.range === "3m";
    const periodOf = t => {
      if (!weekly) return t.date.slice(0, 7) + "-01";
      const dt = parseDate(t.date);
      dt.setDate(dt.getDate() - ((dt.getDay() + 6) % 7)); // back to Monday
      return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
    };
    const byPeriod = new Map();
    for (const t of spend) byPeriod.set(periodOf(t), (byPeriod.get(periodOf(t)) || 0) - t.amount_cents);
    const periods = [...byPeriod.keys()].sort();
    const monthData = periods.map((p, i) => {
      const dt = parseDate(p);
      return weekly
        ? { label: dt.toLocaleDateString("en-US", { month: "short", day: "numeric" }), year: "",
            longLabel: "Week of " + dt.toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" }),
            value: Math.max(0, byPeriod.get(p)) }
        : { label: dt.toLocaleDateString("en-US", { month: "short" }),
            year: i === 0 || dt.getMonth() === 0 ? String(dt.getFullYear()) : "",
            longLabel: dt.toLocaleDateString("en-US", { month: "long", year: "numeric" }), value: Math.max(0, byPeriod.get(p)) };
    });
    $("monthly-card").querySelector("h3").textContent = weekly ? "Spending by week" : "Spending by month";
    window.Charts.columns($("monthly-chart"), monthData);
    window.Charts.table($("monthly-table"), [weekly ? "Week" : "Month", "Spending"], monthData.map(m => [m.longLabel, money(m.value)]), [1]);

    const cats = sumBy(spend, t => t.category);
    $("category-note").textContent = `${whole(total)} across ${cats.length} categories.`;
    window.Charts.bars($("category-chart"), cats.map(([name, value]) => ({ name, value })),
      { total, of: "spending", onClick: r => { state.txCategory = r.name; renderTransactions(); $("transactions-section").scrollIntoView({ behavior: "smooth" }); } });
    window.Charts.table($("category-table"), ["Category", "Spending", "Share"], cats.map(([n, v]) => [n, money(v), Math.round(v / (total || 1) * 100) + "%"]), [1, 2]);

    const merchants = sumBy(spend, t => t.merchant).slice(0, 12);
    window.Charts.bars($("merchant-chart"), merchants.map(([name, value]) => ({ name, value })), { total, of: "spending" });
    window.Charts.table($("merchant-table"), ["Merchant", "Spending"], merchants.map(([n, v]) => [n, money(v)]), [1]);

    const accts = sumBy(spend, t => accountName(t.account_id));
    window.Charts.bars($("account-chart"), accts.map(([name, value]) => ({ name, value })), { total, of: "spending" });
    window.Charts.table($("account-table"), ["Account", "Spending"], accts.map(([n, v]) => [n, money(v)]), [1]);

    for (const t of ["monthly", "category", "merchant", "account"]) {
      const on = state.tables.has(t);
      $(t + "-table").hidden = !on;
      $(t === "monthly" ? "monthly-chart" : t + "-chart").hidden = on;
    }
    renderTransactions();
  }

  function renderTransactions() {
    const d = state.data;
    const catSel = $("tx-category");
    catSel.replaceChildren(el("option", { text: "All categories", attrs: { value: "all" } }),
      ...d.categories.map(c => el("option", { text: c.name, attrs: { value: c.name } })));
    catSel.value = state.txCategory;
    const q = state.txSearch.trim().toLowerCase();
    const rows = d.transactions.filter(inRange).filter(t =>
      (state.txCategory === "all" || t.category === state.txCategory) &&
      (!q || t.merchant.toLowerCase().includes(q) || t.description.toLowerCase().includes(q)));
    const head = el("thead", {}, el("tr", {}, ...[["Date"], ["Merchant"], ["Category"], ["Account"], ["Amount", "num"]]
      .map(([t, c]) => el("th", { text: t, class: c || "" }))));
    const tb = el("tbody");
    for (const t of rows.slice(0, state.txLimit)) {
      const sel = el("select", { attrs: { "aria-label": `Category for ${t.merchant}` },
        on: { change: e => post("/api/category", { merchant_key: t.merchant_key, category: e.target.value }) } },
        ...d.categories.map(c => el("option", { text: c.name, attrs: { value: c.name } })));
      sel.value = t.category;
      const amt = t.amount_cents > 0 ? "+" + money(t.amount_cents) : "−" + money(-t.amount_cents);
      const amountCell = el("td", { class: "num", text: amt });
      if (t.amount_cents > 0) amountCell.style.color = "var(--success-text)";
      tb.append(el("tr", { class: t.kind === "spend" ? "" : "dim" }, el("td", { class: "num", text: fmtDate(t.date) }),
        el("td", { class: "name-cell" }, el("span", { text: t.merchant }), el("span", { class: "desc", text: t.description })),
        el("td", {}, sel), el("td", { text: accountName(t.account_id) }), amountCell));
    }
    if (!rows.length) tb.append(el("tr", {}, el("td", { attrs: { colspan: "5" }, class: "muted", text: "No matching transactions." })));
    $("tx-table").replaceChildren(head, tb);
    const more = $("tx-more");
    more.hidden = rows.length <= state.txLimit;
    more.textContent = `Show more (${(rows.length - state.txLimit).toLocaleString()} left)`;
  }

  // ---------- wiring
  $("account-filter").addEventListener("change", e => { state.account = e.target.value; state.txLimit = 100; renderSpending(); });
  $("tx-search").addEventListener("input", e => { state.txSearch = e.target.value; state.txLimit = 100; renderTransactions(); });
  $("tx-category").addEventListener("change", e => { state.txCategory = e.target.value; state.txLimit = 100; renderTransactions(); });
  for (const id of ["wi-amount", "wi-apr", "wi-months"]) $(id).addEventListener("input", renderWhatIf);
  document.querySelectorAll("#tabs [data-tab]").forEach(b => b.addEventListener("click", () => setTab(b.dataset.tab)));
  $("settings-btn").addEventListener("click", () => setTab(state.tab === "settings" ? "today" : "settings"));
  window.addEventListener("hashchange", () => {
    const t = location.hash.slice(1);
    if (TABS.includes(t) && t !== state.tab) setTab(t);
  });
  $("cal-prev").addEventListener("click", () => { state.calMonth = new Date(state.calMonth.getFullYear(), state.calMonth.getMonth() - 1, 1); state.calDay = null; renderCalendar(); });
  $("cal-next").addEventListener("click", () => { state.calMonth = new Date(state.calMonth.getFullYear(), state.calMonth.getMonth() + 1, 1); state.calDay = null; renderCalendar(); });
  $("tx-more").addEventListener("click", () => { state.txLimit += 200; renderTransactions(); });
  document.querySelectorAll(".table-toggle").forEach(b => b.addEventListener("click", () => {
    const t = b.dataset.target;
    state.tables.has(t) ? state.tables.delete(t) : state.tables.add(t);
    b.textContent = state.tables.has(t) ? (t === "calendar" ? "Calendar" : "Chart") : (t === "calendar" ? "List" : "Table");
    if (state.data) render();
  }));
  // SVG viewBoxes and percentage-width bars already resize with CSS. Rebuilding the page here
  // used to erase unsaved Settings fields and move keyboard focus away from the active input.
  window.addEventListener("resize", window.Charts.hideTip);
  load();
})();
