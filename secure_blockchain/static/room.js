// The control room: fetches the state and hands it to each view.

import { $, act, api, clock, draw, el, money, plural, short, toast } from "./lib.js";
import { payment, renderChain } from "./chain.js";
import { renderContract } from "./contract.js";
import { renderMap } from "./map.js";
import { renderTrail } from "./trail.js";

let setup;
let state;
let version = -1;
let wasRunning = false;

// --- views ---

function showStage(name) {
  for (const tab of document.querySelectorAll("[role=tab]")) {
    const selected = tab.dataset.stage === name;
    tab.setAttribute("aria-selected", String(selected));
    $(tab.getAttribute("aria-controls")).hidden = !selected;
  }
}
for (const tab of document.querySelectorAll("[role=tab]")) tab.addEventListener("click", () => showStage(tab.dataset.stage));
for (const button of document.querySelectorAll("[data-close]")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}

// --- scenarios ---

function renderScenarios() {
  const running = Boolean(state.job?.running);
  draw($("scenarios"), [setup.operator, running, state.job?.id, state.auto_mine], () => {
    const groups = [...new Set(setup.scenarios.map((scenario) => scenario.group))];
    return [
      ...groups.map((group) => el("section", {},
        el("h2", {}, group),
        setup.scenarios.filter((scenario) => scenario.group === group).map((scenario) => {
          const current = state.job?.id === scenario.id;
          return el("button", {
            class: `scenario ${current ? "current" : ""}`,
            disabled: !setup.operator || running,
            onclick: (event) => act(event.currentTarget, () => api(`scenarios/${scenario.id}`, {})),
          }, el("strong", {}, scenario.title), el("span", {}, current && running ? "Running…" : scenario.text));
        }))),
      setup.operator
        ? el("label", { class: "check" },
            el("input", {
              type: "checkbox", checked: state.auto_mine,
              onchange: (event) => act(event.target, () => api("settings", { auto_mine: event.target.checked })),
            }), "Mine waiting payments automatically")
        : el("p", { class: "muted" }, "You are watching. The operator starts the scenarios."),
    ];
  });
}

const TAGS = { blocked: ["good", "Held"], breached: ["bad", "Breached"] };
function step(item) {
  const tag = TAGS[item.kind];
  return [el("h3", {}, item.title, tag && el("span", { class: `tag ${tag[0]}` }, tag[1])), el("p", {}, item.detail)];
}

function renderNarration() {
  const job = state.job;
  draw($("narration"), [job?.id, job?.steps, job?.running, job?.headline], () => {
    if (!job) return el("p", { class: "muted" }, "The network is running normally. Start a scenario to see it under attack.");
    const all = job.steps.length > 1 && el("button", { onclick: showSteps }, `All ${job.steps.length} steps`);
    if (!job.running) {
      const tone = { breached: "bad", safe: "good", error: "warn" }[job.outcome];
      return el("div", { class: `verdict ${tone}` }, el("div", {}, el("h3", {}, job.headline), el("p", {}, job.summary)), all);
    }
    const latest = job.steps.at(-1);
    return el("div", { class: "step" }, el("div", {}, latest ? step(latest) : el("h3", {}, `${job.title}: getting ready…`)), all);
  });
}

function showSteps() {
  const job = state.job;
  $("details").replaceChildren(
    el("h2", {}, job.title),
    el("ol", { class: "steps" }, job.steps.map((item) => el("li", {}, step(item)))),
    el("div", { class: "row" }, el("button", { onclick: () => $("details").close() }, "Close")));
  $("details").showModal();
}

// --- alerts ---

let seenAlerts = null;
function renderAlerts() {
  draw($("alerts"), state.alerts, () => {
    const items = state.alerts.map((alert) => el("article", {
      class: `alert ${alert.severity} ${seenAlerts && !seenAlerts.has(alert.id) ? "new" : ""}`,
    },
      el("p", { class: "meta" }, el("span", {}, alert.severity), el("time", {}, clock(alert.time))),
      el("h3", {}, alert.title), el("p", {}, alert.text)));
    seenAlerts = new Set(state.alerts.map((alert) => alert.id));
    return items.length ? items : el("p", { class: "muted" }, "Nothing suspicious so far.");
  });
}

// --- accounts ---

const GROUPS = { customer: "Customers", phone: "Phones", suspect: "Suspects", bank: "Banks", service: "Services" };
function renderAccounts() {
  draw($("accounts"), state.accounts, () => Object.entries(GROUPS).flatMap(([group, title]) => {
    const rows = state.accounts.filter((account) => account.group === group);
    return rows.length ? [
      el("tr", { class: "group" }, el("th", { colSpan: 3 }, title)),
      ...rows.map((account) => el("tr", {},
        el("td", {}, account.name),
        el("td", { class: "mono muted", title: account.address }, short(account.address)),
        el("td", { class: "number" }, money(account.balance)))),
    ] : [];
  }));
  draw($("pending"), state.pending, () => state.pending.length
    ? state.pending.map((tx) => payment(tx, state.names))
    : el("p", { class: "muted" }, "Nothing is waiting."));

  const form = $("pay");
  form.hidden = !setup.operator;
  if (!form.from.options.length) {
    const own = state.accounts.filter((account) => account.group !== "phone");
    for (const select of [form.from, form.to]) select.append(...own.map((account) => el("option", {}, account.name)));
    form.from.value = "Alice";
    form.to.value = "Bob";
    form.bank.append(...state.nodes.map((node, index) => el("option", { value: index }, node.name)));
  }
}
$("pay").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.target;
  act(form.querySelector("button"), () => api("pay", {
    from: form.from.value, to: form.to.value, amount: form.amount.value, fee: form.fee.value, bank: Number(form.bank.value),
  }));
});

function renderRisk() {
  const percent = (p) => (p >= 0.9995 ? "100%" : p < 0.0001 ? "<0.01%" : `${(p * 100).toFixed(p < 0.01 ? 2 : 1)}%`);
  $("risk").replaceChildren(
    el("thead", {}, el("tr", {}, el("th", {}, "Attacker's share"), setup.risk[0].chances.map((_, i) => el("th", { class: "number" }, String(i + 1))))),
    el("tbody", {}, setup.risk.map((row) => el("tr", {}, el("th", {}, `${row.share}%`), row.chances.map((p) => {
      const cell = el("td", { class: "number" }, percent(p));
      cell.style.backgroundColor = `rgb(229 83 75 / ${(p * 0.45).toFixed(3)})`;
      return cell;
    })))));
}

// --- header ---

function renderHeader() {
  const online = state.nodes.filter((node) => node.online);
  const agree = new Set(online.map((node) => node.tip)).size === 1;
  $("agreement").textContent = !online.length ? "No bank is reachable"
    : `${online.length} of ${state.nodes.length} banks online, ${agree ? "ledgers match" : "ledgers differ"}`;
  $("login-open").textContent = setup.operator ? "Log out" : "Operator login";
  $("join-count").textContent = `${plural(state.participants, "phone")} joined${state.joining_open ? "" : ". Joining is closed."}`;
  $("join-toggle").hidden = !setup.operator;
  $("join-toggle").textContent = state.joining_open ? "Close joining" : "Open joining";
}
$("join-open").addEventListener("click", async () => {
  // The laptop may have moved to another network since the page was opened.
  await loadSetup().catch(() => {});
  $("join").querySelector("img").src = `/qr.svg?${Date.now()}`;
  $("join").showModal();
});
$("join-toggle").addEventListener("click", (event) => act(event.target, () => api("settings", { joining_open: !state.joining_open })));
$("login-open").addEventListener("click", async () => {
  if (!setup.operator) return $("login").showModal();
  await api("logout", {}).catch((error) => toast(error.message));
  await loadSetup();
});

async function logIn(password) {
  await api("login", { password });
  await loadSetup();
}
$("login").querySelector("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    await logIn(form.password.value);
    form.reset();
    form.querySelector(".error").textContent = "";
    $("login").close();
  } catch (error) {
    form.querySelector(".error").textContent = error.message;
  }
});

// --- refreshing ---

async function loadSetup() {
  setup = await api("setup");
  $("join-url").textContent = setup.join_url;
  $("join-code").hidden = !setup.phones_can_join;
  $("join-local").hidden = setup.phones_can_join;
  if (state) render();
}

function render() {
  if (!state.blocks) return; // no bank has answered yet
  const running = Boolean(state.job?.running);
  if (running && !wasRunning) showStage(setup.scenarios.find((scenario) => scenario.id === state.job.id).stage);
  wasRunning = running;
  renderHeader();
  renderScenarios();
  renderNarration();
  renderAlerts();
  renderAccounts();
  renderMap(state, setup.operator);
  renderContract(state, setup);
  renderTrail(state);
  renderChain(state);
}

async function poll() {
  try {
    const fresh = await api(`state?version=${version}`);
    if (fresh) {
      state = fresh;
      version = fresh.version;
      render();
    }
  } catch (error) {
    $("agreement").textContent = error.message;
    version = -1;
  }
  setTimeout(poll, document.hidden ? 3000 : 500);
}

async function start() {
  // run_demo.py opens the page with the password after #, which never leaves the browser.
  const key = new URLSearchParams(location.hash.slice(1)).get("operator");
  if (key) {
    history.replaceState(null, "", location.pathname);
    await logIn(key).catch((error) => toast(error.message));
  }
  if (!setup) await loadSetup();
  renderRisk();
  poll();
}
start().catch((error) => toast(error.message));
