// The blockchain strip at the bottom, with competing branches underneath, and
// the window that shows what is inside a block.

import { $, api, clock, draw, el, money, plural, short, toast } from "./lib.js";

const SHOWN = 24;

export function describe(tx, names) {
  const name = (address) => names[address] ?? short(address);
  if (tx.action === "deploy") return `${name(tx.sender)} publishes ${name(tx.recipient)}`;
  if (tx.action === "call") return `${name(tx.sender)} runs ${JSON.parse(tx.data).function}() on ${name(tx.recipient)}`;
  return `${name(tx.sender)} to ${name(tx.recipient)}`;
}

export function payment(tx, names, button = null) {
  return el("div", { class: "payment" },
    el("strong", {}, `${money(tx.amount)} SLC`),
    el("span", {}, describe(tx, names)),
    tx.result && !tx.result.ok && el("span", { class: "tag bad" }, "Failed"),
    button);
}

async function showReceipt(txid, state) {
  try {
    const receipt = await api(`receipts/${txid}`);
    const tx = receipt.transaction;
    const check = (ok, text) => el("li", {}, el("span", { class: `tag ${ok ? "good" : ""}` }, ok ? "Yes" : "No"), ` ${text}`);
    $("details").replaceChildren(
      el("h2", {}, "Receipt"),
      el("p", {}, `${describe(tx, state.names)}, ${money(tx.amount)} SLC`),
      el("ul", {},
        check(true, "Signed with the sender's private key"),
        check(receipt.in_block, `In block ${receipt.block_index}, shown by its Merkle proof`),
        check(receipt.final, `Final (${receipt.confirmations} of ${state.finality} confirmations)`)),
      el("dl", {},
        el("dt", {}, "Transaction"), el("dd", { class: "mono" }, tx.txid),
        el("dt", {}, "Merkle root"), el("dd", { class: "mono" }, receipt.merkle_root),
        el("dt", {}, "Signature"), el("dd", { class: "mono" }, tx.signature)),
      el("div", { class: "row" }, el("button", { onclick: () => $("details").close() }, "Close")));
  } catch (error) {
    toast(error.message);
  }
}

function showBlock(block, state) {
  const rows = [
    ["Hash", block.hash], ["Previous hash", block.previous_hash], ["Merkle root", block.merkle_root],
    ["Nonce", block.nonce.toLocaleString("en-US")], ["Difficulty", `${block.difficulty} zero bits`],
    ["Mined by", block.index ? state.names[block.miner] ?? short(block.miner) : "Nobody, this is the first block"],
    ["Time", clock(block.timestamp)],
  ];
  $("details").replaceChildren(
    el("h2", {}, `Block ${block.index}`),
    el("dl", {}, rows.map(([label, value]) => [el("dt", {}, label), el("dd", { class: "mono" }, value)])),
    ...(block.transactions.length
      ? block.transactions.map((tx) => payment(tx, state.names, el("button", { onclick: () => showReceipt(tx.txid, state) }, "Receipt")))
      : [el("p", { class: "muted" }, "No payments in this block.")]),
    el("div", { class: "row" }, el("button", { onclick: () => $("details").close() }, "Close")));
  $("details").showModal();
}

export function renderChain(state) {
  const blocks = state.blocks.slice(0, SHOWN).reverse();
  const first = blocks[0].index;
  const key = [blocks.map((block) => block.hash), state.branches];
  const changed = draw($("chain"), key, () => {
    const grid = el("div", { class: "blocks" });
    for (const block of blocks) {
      const card = el("button", { class: "block", onclick: () => showBlock(block, state) },
        el("strong", {}, `Block ${block.index}`),
        el("span", { class: "mono" }, short(block.hash)),
        el("span", {}, block.transactions.length ? plural(block.transactions.length, "payment") : "Empty"));
      card.style.gridColumn = block.index - first + 1;
      grid.append(card);
    }
    const used = new Set();
    for (const branch of state.branches) {
      for (const block of branch.blocks.filter((b) => b.index >= first)) {
        const column = block.index - first + 1;
        let row = 2;
        while (used.has(`${row}/${column}`)) row += 1;
        used.add(`${row}/${column}`);
        const card = el("div", { class: `block is-${branch.kind}` },
          el("strong", {}, branch.label), el("span", { class: "mono" }, short(block.hash)));
        card.style.gridColumn = column;
        card.style.gridRow = row;
        grid.append(card);
      }
    }
    return grid;
  });
  if (changed) $("chain").scrollLeft = $("chain").scrollWidth;
}
