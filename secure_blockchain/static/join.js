// The phone wallet.

import { $, act, api, draw, el, money, toast } from "./lib.js";

const KEY = "secure-blockchain-wallet";
let token = localStorage.getItem(KEY);
const own = () => ({ "X-Wallet": token });
const STATUS = { waiting: "Waiting for a block", confirmed: "Confirmed", final: "Final" };

function show() {
  $("start").hidden = Boolean(token);
  $("wallet").hidden = !token;
}

async function refresh() {
  const wallet = await api("wallet", null, own());
  $("owner").textContent = `${wallet.name}'s wallet`;
  $("balance").textContent = money(wallet.available);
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

show();
poll();
