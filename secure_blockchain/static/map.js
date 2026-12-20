// The live network map: three banks, and everything that travels between them.

import { $, act, api, calm, draw, el, plural, short, svg } from "./lib.js";

const PLACES = {
  customers: [85, 14],
  mallory: [15, 14],
  0: [50, 20],
  1: [22, 74],
  2: [78, 74],
};
const LINKS = [[0, 1], [0, 2], [1, 2]];
const ATTACKS = new Set(["tamper", "forge", "replay", "double_spend", "majority", "majority_final", "heist", "patched"]);

let lastEvent = null;
let cards;
let traffic;
const lines = [];

function setUp() {
  const wires = svg("svg", { viewBox: "0 0 100 100", preserveAspectRatio: "none", "aria-hidden": "true" });
  const wire = (from, to, kind) => {
    const [x1, y1] = PLACES[from];
    const [x2, y2] = PLACES[to];
    const line = svg("line", { x1, y1, x2, y2, class: kind });
    wires.append(line);
    return line;
  };
  for (const bank of [0, 1, 2]) wire("customers", bank, "faint");
  for (const [a, b] of LINKS) lines.push({ a, b, line: wire(a, b, "wire") });
  cards = el("div");
  traffic = el("div", { "aria-hidden": "true" });
  const legend = el("p", { class: "legend" },
    el("span", { class: "dot is-payment" }), "Payment",
    el("span", { class: "dot is-block" }), "Block",
    el("span", { class: "dot is-attack" }), "Attack");
  $("map").replaceChildren(wires, traffic, cards, legend);
}

function place(node, key) {
  node.style.left = `${PLACES[key][0]}%`;
  node.style.top = `${PLACES[key][1]}%`;
  return node;
}

function bankCard(node, index, others, operator) {
  const differs = node.online && others.some((other) => other.online && other.tip !== node.tip);
  const state = !node.online ? "Offline" : !node.connected ? "Cut off" : differs ? "Different ledger" : "In agreement";
  const tone = !node.online || !node.connected ? "bad" : differs ? "warn" : "good";
  return place(el("article", { class: `bank ${tone}`, id: `bank-${index}` },
    el("h3", {}, node.name),
    el("p", { class: `state ${tone}` }, state),
    node.online && el("p", {}, `Block ${node.height} `, el("span", { class: "mono muted" }, short(node.tip))),
    node.online && el("p", { class: "muted" }, node.pending ? `${plural(node.pending, "payment")} waiting` : "Nothing waiting"),
    operator && node.online && el("div", { class: "row" },
      el("button", { onclick: (e) => act(e.target, () => api(`banks/${index}/mine`, {})) }, "Mine"),
      el("button", {
        onclick: (e) => act(e.target, () => api(`banks/${index}/connection`, { connected: !node.connected })),
      }, node.connected ? "Cut off" : "Reconnect"))), index);
}

function travel(kind, from, to, delay = 0, refused = false) {
  if (calm.matches || document.hidden) return;
  const [x1, y1] = PLACES[from];
  const [x2, y2] = PLACES[to];
  const item = el("i", { class: `dot is-${kind}` });
  traffic.append(item);
  const at = (x, y, opacity = 1) => ({ left: `${x}%`, top: `${y}%`, opacity });
  // A refused item bounces off before it reaches the bank.
  const path = refused
    ? [at(x1, y1), at(x1 + (x2 - x1) * 0.72, y1 + (y2 - y1) * 0.72), at(x1 + (x2 - x1) * 0.5, y1 + (y2 - y1) * 0.5 + 12, 0)]
    : [at(x1, y1), at(x2, y2)];
  item.animate(path, { duration: refused ? 1100 : 800, delay, easing: "ease-in-out", fill: "both" }).finished
    .then(() => item.remove(), () => item.remove());
}

function flash(index, kind) {
  const card = $(`bank-${index}`);
  if (card && !calm.matches) card.animate([{ boxShadow: `0 0 0 4px var(--${kind})` }, { boxShadow: "0 0 0 0 transparent" }], 900);
}

function animate(event, state) {
  const attacking = state.job?.running && ATTACKS.has(state.job.id);
  const bank = event.node;
  if (event.kind === "transaction" && event.source === "client") {
    travel("payment", "customers", bank);
    for (const other of [0, 1, 2]) {
      if (other !== bank && state.nodes[bank].connected && state.nodes[other].connected) travel("payment", bank, other, 800);
    }
  } else if (event.kind === "block" && event.source === "mined") {
    flash(bank, "good");
    for (const other of [0, 1, 2]) {
      if (other !== bank && state.nodes[bank].connected && state.nodes[other].connected) travel("block", bank, other, 150);
    }
  } else if (event.kind === "block" && event.source === "client") {
    travel("attack", "mallory", bank);
    for (const other of [0, 1, 2]) if (other !== bank) travel("attack", bank, other, 800);
  } else if (event.kind === "reorg") {
    flash(bank, "bad");
  } else if (event.kind === "rejected" && event.code !== "edited_file") {
    travel("attack", attacking ? "mallory" : "customers", bank, 0, true);
  }
}

export function renderMap(state, operator) {
  if (!cards) setUp();
  const attacking = Boolean(state.job?.running && ATTACKS.has(state.job.id));
  draw(cards, [state.nodes, operator, attacking, state.participants], () => [
    place(el("article", { class: "outsider" }, el("h3", {}, "Customers"),
      el("p", { class: "muted" }, state.participants ? `${plural(state.participants, "phone")} joined` : "No phones yet")), "customers"),
    place(el("article", { class: `outsider ${attacking ? "bad" : "idle"}` }, el("h3", {}, "Mallory"),
      el("p", { class: "muted" }, attacking ? "Attacking" : "Attacker")), "mallory"),
    ...state.nodes.map((node, index) => bankCard(node, index, state.nodes, operator)),
  ]);
  for (const { a, b, line } of lines) {
    const up = state.nodes[a].connected && state.nodes[b].connected;
    line.setAttribute("class", up ? "wire" : "wire cut");
  }
  const newest = state.feed.at(-1)?.id ?? 0;
  if (lastEvent !== null) state.feed.filter((event) => event.id > lastEvent).slice(-12).forEach((event) => animate(event, state));
  lastEvent = newest;
}
