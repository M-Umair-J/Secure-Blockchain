// The money trail: where stolen money went, drawn from top to bottom.

import { $, draw, el, money, svg } from "./lib.js";

const BOX = { width: 128, height: 44, gapX: 16, gapY: 42 };

function graph(trail, names) {
  const rows = [[{ address: trail.victim, held: null, hop: -1 }]];
  for (const account of trail.accounts) (rows[account.hop + 1] ??= []).push(account);
  const widest = Math.max(...rows.map((row) => row.length));
  const width = widest * (BOX.width + BOX.gapX) + BOX.gapX;
  const height = rows.length * (BOX.height + BOX.gapY) - BOX.gapY + 8;

  const at = {};
  rows.forEach((row, level) => row.forEach((account, i) => {
    at[account.address] = {
      x: width / 2 + (i - (row.length - 1) / 2) * (BOX.width + BOX.gapX),
      y: 4 + level * (BOX.height + BOX.gapY),
    };
  }));

  const flows = [{ from: trail.victim, to: trail.thief, amount: trail.stolen }, ...trail.flows];
  const edges = flows.filter((flow) => at[flow.from] && at[flow.to]).map((flow) => {
    const a = at[flow.from];
    const b = at[flow.to];
    const down = b.y > a.y;
    const y1 = a.y + (down ? BOX.height : 0);
    const y2 = b.y + (down ? 0 : BOX.height);
    const bend = (y2 - y1) / 2;
    const path = svg("path", {
      d: `M${a.x} ${y1} C${a.x} ${y1 + bend} ${b.x} ${y2 - bend} ${b.x} ${y2}`,
      class: "flow",
      "stroke-width": 1.5 + 10 * (flow.amount / trail.stolen),
    });
    path.append(svg("title", {}, `${names[flow.from]} to ${names[flow.to]}: ${money(flow.amount)} SLC`));
    return path;
  });

  const boxes = rows.flat().map((account) => {
    const { x, y } = at[account.address];
    const name = (names[account.address] ?? "Unknown").slice(0, 20);
    const kind = account.hop === -1 ? "victim" : name === "Crypto exchange" ? "exit" : account.held ? "holding" : "passed";
    const label = account.hop === -1 ? `lost ${money(trail.stolen)}` : account.held ? `holds ${money(account.held)}` : "passed it on";
    return svg("g", { class: kind, transform: `translate(${x - BOX.width / 2} ${y})` },
      svg("rect", { width: BOX.width, height: BOX.height, rx: 6 }),
      svg("text", { x: BOX.width / 2, y: 18, class: "name" }, name),
      svg("text", { x: BOX.width / 2, y: 35 }, label));
  });
  const picture = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "Flow of the stolen money" }, edges, boxes);
  picture.style.maxWidth = `${width * 1.6}px`;
  return picture;
}

export function renderTrail(state) {
  const trail = state.trails.find((t) => t.txid === state.job?.trail) ?? state.trails.at(-1);
  draw($("stage-trail"), [trail, trail && Object.keys(state.names).length], () => {
    if (!trail) {
      return el("div", { class: "empty" }, el("h2", {}, "No theft to trace"),
        el("p", { class: "muted" }, "Run “Rob the vault” first. This view then follows every stolen coin through the ledger."));
    }
    return [
      el("h2", {}, `${money(trail.stolen)} SLC stolen in block ${trail.block}`),
      el("p", { class: "muted" }, "Amounts show the stolen share only. If half of an account's money is stolen, half of each payment it makes counts."),
      graph(trail, state.names),
    ];
  });
}
