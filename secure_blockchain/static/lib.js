// Small helpers shared by all views.

export const $ = (id) => document.getElementById(id);
export const calm = matchMedia("(prefers-reduced-motion: reduce)");

// Build elements from data. Text is never parsed as HTML.
function build(node, props, children) {
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.setAttribute("class", value);
    else if (key in node && typeof node[key] !== "object") node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}
export const el = (tag, props = {}, ...children) => build(document.createElement(tag), props, children);
export const svg = (tag, attributes = {}, ...children) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  node.append(...children.flat(Infinity));
  return node;
};

export const money = (cents) =>
  (cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const short = (hash) => `${hash.slice(0, 8)}…${hash.slice(-4)}`;
export const clock = (ms) => new Date(ms).toLocaleTimeString();
export const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

export async function api(path, data, headers = {}) {
  const options = { headers };
  if (data) {
    options.method = "POST";
    options.headers = { ...headers, "Content-Type": "application/json" };
    options.body = JSON.stringify(data);
  }
  let response;
  try {
    response = await fetch(`/api/${path}`, options);
  } catch {
    throw new Error("No connection to Secure Blockchain.");
  }
  if (response.status === 204) return null;
  const body = await response.json().catch(() => ({ message: "Something went wrong on the server." }));
  if (!response.ok) throw Object.assign(new Error(body.message), { code: body.code });
  return body;
}

let toastTimer;
export function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 5000);
}

// Run a button's action once and show what went wrong, if anything.
export async function act(button, action) {
  button.disabled = true;
  try {
    await action();
  } catch (error) {
    toast(error.message);
  }
  button.disabled = false;
}

// Redraw an area only if its data changed, so focus and scrolling survive.
const drawn = new Map();
export function draw(target, data, make) {
  const key = JSON.stringify(data);
  if (drawn.get(target) === key) return false;
  drawn.set(target, key);
  target.replaceChildren(...[make()].flat(Infinity));
  return true;
}
