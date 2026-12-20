// The public home page: live numbers for everyone, and a wallet for those who join.

import { $, act, api, calm, draw, el, money, plural, short, toast } from "./lib.js";

const KEY = "secure-blockchain-wallet";
let token = localStorage.getItem(KEY);
const own = () => ({ "X-Wallet": token });
const STATUS = { waiting: "Waiting for a block", confirmed: "Confirmed", final: "Final" };

function show() {
  $("start").hidden = Boolean(token);
  $("wallet").hidden = !token;
}

// --- the vault ---

function vaultCard(vault) {
  const button = (text, path) => el("button", {
    class: "primary",
    onclick: (event) => act(event.currentTarget, async () => {
      await api(`wallet/vault/${path}`, {}, own());
      await refresh();
    }),
  }, text);
  const card = (tone, title, text, extra) =>
    el("div", { class: `vault ${tone}` }, el("h2", {}, title), el("p", {}, text), extra);
  switch (vault?.status) {
    case "open":
      return card("open", "The vault is open", "A shared savings vault, run by a smart contract. Put your coins in before it closes.",
        button("Put my coins in the vault", "deposit"));
    case "inside":
      return card("open", "Your coins are in the vault", `${plural(vault.phones, "phone")} put money in. Watch the big screen.`);
    case "moving":
      return card("open", "One moment", "The banks are confirming it.");
    case "stolen":
      return card("stolen", "Your coins were stolen",
        `The vault still says it owes you ${money(vault.owed)} SLC. It only has ${money(vault.held)} SLC left for everyone.`);
    case "safe":
      return card("safe", "Your coins are safe", `The vault holds ${money(vault.owed)} SLC for you.`,
        button("Take my coins out", "withdraw"));
  }
  return null;
}

let vaultStatus;
function renderVault(vault) {
  const { seconds, ...fixed } = vault ?? {};
  draw($("vault"), fixed, () => vaultCard(vault) ?? []);
  if (seconds !== undefined) $("vault").querySelector("h2").textContent = `The vault is open: ${seconds} s left`;
  const status = vault?.status;
  if (vaultStatus !== undefined && status !== vaultStatus && ["open", "stolen", "safe"].includes(status)) {
    navigator.vibrate?.(status === "stolen" ? [300, 100, 300, 100, 600] : 200);
    $("vault").scrollIntoView({ block: "center", behavior: calm.matches ? "auto" : "smooth" });
  }
  vaultStatus = status ?? null;
}

// --- the wallet ---

async function refresh() {
  const wallet = await api("wallet", null, own());
  $("owner").textContent = `${wallet.name}'s wallet`;
  $("balance").textContent = money(wallet.available);
  renderVault(wallet.vault);
  const arriving = wallet.history.filter((item) => item.status === "waiting" && !item.sent).reduce((sum, item) => sum + item.amount, 0);
  $("waiting").textContent = arriving ? `${money(arriving)} SLC is on its way` : "";
  const choice = $("pay").to.value;
  if (draw($("pay").to, wallet.people, () => wallet.people.map((name) => el("option", {}, name))) && wallet.people.includes(choice)) {
    $("pay").to.value = choice;
  }
  draw($("history"), wallet.history, () => wallet.history.length
    ? wallet.history.map((item) => el("div", { class: "payment" },
        el("strong", {}, `${item.sent ? "−" : "+"}${money(item.amount)}`),
        el("span", {}, `${item.sent ? "to" : "from"} ${item.other}`),
        el("span", {}, STATUS[item.status])))
    : el("p", { class: "muted" }, "No payments yet."));
}

async function poll() {
  if (token && !document.hidden) {
    try {
      await refresh();
    } catch (error) {
      if (error.code === "unknown_wallet") {
        localStorage.removeItem(KEY);
        token = null;
        show();
      }
      toast(error.message);
    }
  }
  setTimeout(poll, 1500);
}

$("join").addEventListener("submit", (event) => {
  event.preventDefault();
  act(event.target.querySelector("button"), async () => {
    ({ token } = await api("wallet/join", { name: event.target.name.value }));
    localStorage.setItem(KEY, token);
    show();
    await refresh();
  });
});
$("pay").addEventListener("submit", (event) => {
  event.preventDefault();
  act(event.target.querySelector("button"), async () => {
    await api("wallet/pay", { to: event.target.to.value, amount: event.target.amount.value }, own());
    event.target.amount.value = "";
    await refresh();
  });
});

// --- live numbers ---

async function live() {
  if (!document.hidden) {
    try {
      const stats = await api("stats");
      $("banks").textContent = `${plural(stats.banks, "bank")} online`;
      for (const name of ["people", "payments", "blocks"]) $(name).textContent = stats[name].toLocaleString("en-US");
      $("running").hidden = !stats.running;
      $("running").textContent = stats.running ? `Happening now: ${stats.running}` : "";
      draw($("latest"), stats.latest, () => stats.latest.map((block) => el("li", {},
        el("strong", {}, `Block ${block.index}`), el("span", { class: "mono" }, short(block.hash)),
        el("span", {}, block.index ? `${block.miner}, ${plural(block.payments, "transaction")}` : "Where it all started"))));
      $("join").querySelector("button").disabled = !stats.joining_open;
    } catch {
      $("banks").textContent = "Connecting…";
    }
  }
  setTimeout(live, 2500);
}

show();
live();
poll();
