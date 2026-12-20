// The contract view: the vault's code, and the attack running through it.

import { $, calm, draw, el, money, plural } from "./lib.js";

const PAY = "send(caller, amount)";
const RESET = "balances[caller] = 0";
let timers = [];

function code(source) {
  const lines = source.trimEnd().split("\n");
  const pay = lines.findIndex((line) => line.trim() === PAY);
  const reset = lines.findIndex((line) => line.trim() === RESET);
  const tone = pay < reset ? "bad" : "good";
  return el("pre", { class: "code" }, lines.map((line, i) =>
    el("span", { class: i === pay || i === reset ? tone : null }, line || " ")));
}

function comparison(contracts) {
  return el("div", { class: "split" },
    el("div", {}, el("h2", {}, "Vulnerable vault"), code(contracts.vulnerable),
      el("p", { class: "muted" }, "Pays first and updates the balance afterwards. The receiver can ask again in between.")),
    el("div", {}, el("h2", {}, "Patched vault"), code(contracts.patched),
      el("p", { class: "muted" }, "Updates the balance first. A second request finds nothing left to withdraw.")));
}

// Everyone with money in the vault. They turn red as it is emptied.
function crowd(owners) {
  return el("ul", { class: `crowd ${owners.length > 150 ? "many packed" : owners.length > 60 ? "many" : ""}` },
    owners.map((owner) => el("li", { title: `${money(owner.amount)} SLC` }, owner.name)));
}

function filling(job, vault) {
  return el("div", { class: "filling" },
    el("h2", {}, "The vault is open. Put your coins in!"),
    el("p", { id: "countdown", class: "countdown" }, String(job.seconds_left)),
    el("p", { class: "total" }, `${money(vault.balance)} SLC from ${plural(vault.owners.length, "person").replace("persons", "people")}`),
    crowd(vault.owners));
}

function findRun(state, txid) {
  for (const block of state.blocks) {
    const tx = block.transactions.find((candidate) => candidate.txid === txid);
    if (tx) return tx;
  }
  return null;
}

function replay(tx, state) {
  const { trace, ok, error } = tx.result;
  const name = (address) => (state.names[address] ?? address).replace(" (contract)", "");
  const vault = trace.find((step) => step.type === "call" && step.function === "deposit")?.contract;
  const source = state.contracts[vault]?.source;
  if (!source) return null;

  const payouts = trace.filter((step) => step.type === "transfer" && step.from === vault);
  const full = payouts.length ? payouts[0].left + payouts[0].amount : 1;
  const untouched = full - tx.amount;
  const balance = el("strong", {}, money(full));
  const bar = el("i");
  const owners = state.contracts[vault].owners;
  const people = crowd(owners);
  const setBalance = (value) => {
    const robbed = Math.round(owners.length * Math.min(1, Math.max(0, 1 - value / untouched)));
    [...people.children].forEach((person, i) => person.classList.toggle("robbed", i < robbed));
    balance.textContent = money(value);
    bar.style.width = `${(100 * value) / full}%`;
    bar.className = value < untouched ? "low" : "";
  };
  setBalance(full);

  const rows = trace.map((step) => {
    const row = step.type === "call"
      ? el("li", { class: step.reentrant && step.contract === vault ? "again" : null },
          `${name(step.contract)}.${step.function}()`, step.reentrant && step.contract === vault && el("b", {}, "entered again"))
      : el("li", { class: "paid" }, `${name(step.from)} pays ${name(step.to)} ${money(step.amount)}`);
    row.style.paddingLeft = `${0.5 + Math.min(step.depth, 22) * 0.55}rem`;
    return row;
  });
  rows.push(el("li", { class: ok ? "end bad" : "end good" }, ok ? "Finished. Nothing is undone." : `Failed: ${error}. Everything is undone.`));
  const list = el("ol", { class: "trace" }, rows);

  timers.forEach(clearTimeout);
  timers = [];
  const show = (i) => {
    rows[i].classList.add("shown");
    list.scrollTop = list.scrollHeight;
    const step = trace[i];
    if (step?.type === "transfer" && step.from === vault) setBalance(step.left);
    if (!step && !ok) setBalance(untouched);
  };
  rows.forEach((row, i) => {
    if (calm.matches) queueMicrotask(() => show(i));
    else {
      row.hidden = true;
      timers.push(setTimeout(() => { row.hidden = false; show(i); }, 400 + i * 170));
    }
  });

  return el("div", { class: "split attack" },
    el("div", {}, el("h2", {}, name(vault)), code(source),
      el("p", { class: "muted" }, ok
        ? "The vault pays before it updates the balance, so each nested call sees the old balance."
        : "The balance is already zero when the second request arrives.")),
    el("div", { class: "run" },
      el("div", { class: "meter" }, el("span", {}, "Money in the vault (SLC)"), balance, el("div", {}, bar)),
      list,
      el("button", { onclick: () => { $("stage-contract").replaceChildren(replay(tx, state)); } }, "Play again")),
    people);
}

export function renderContract(state, setup) {
  const job = state.job;
  const open = job?.running && job.vault_open && state.contracts[job.vault];
  if (open) {
    draw($("stage-contract"), [job.vault, open.owners.length, open.balance], () => filling(job, open));
    $("countdown").textContent = job.seconds_left;
    return;
  }
  const txid = job?.txid;
  const tx = txid && findRun(state, txid);
  draw($("stage-contract"), [tx ? txid : null], () => (tx && replay(tx, state)) || comparison(setup.contracts));
}
