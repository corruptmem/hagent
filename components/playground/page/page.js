"use strict";
const $ = (id) => document.getElementById(id);
const make = (tag, name, text) => {
  const e = document.createElement(tag);
  if (name) e.className = name;
  if (text !== undefined) e.textContent = text;
  return e;
};
// The whole request is one line of JSON. An answer in parts is not JSON: it stays.
const indented = (text) => { try { return pretty(JSON.parse(text)); } catch { return text; } };
const pretty = (v) => typeof v === "string" ? v : JSON.stringify(v, null, 2);
const count = (v) => (v ?? 0).toLocaleString();
// The address names the shown agent and chat: #agent=ID&chat=2. Without a chat, the page
// follows the newest call of the agent.
const place = () => {
  const q = new URLSearchParams(location.hash.slice(1));
  const chat = q.get("chat");
  return { agent: q.get("agent"), fork: chat === null ? null : Number(chat) - 1 };
};
const address = (agent, fork) =>
  `#${new URLSearchParams({ agent, ...(fork === null ? {} : { chat: fork + 1 }) })}`;
const link = (text, fork) => {
  const a = make("a", "", text);
  a.href = address(state.agent, fork);
  return a;
};
let state = null, chat = null, seen = "", shown = "";
const rows = new Map(); // The shown rows: id -> [element, its data as text].

// A closed part. Its content is made when it opens.
function fold(title, fill, open = false) {
  const box = make("details");
  box.append(make("summary", "", title));
  box.addEventListener("toggle", () => { if (box.open && box.children.length === 1) box.append(...[fill()].flat()); });
  if (open) { box.append(...[fill()].flat()); box.open = true; }
  return box;
}
const block = (v) => make("pre", "", pretty(v));

function argumentsOf(value) {
  // The arguments of a tool: one line for each short value, else a block.
  let found = value;
  if (typeof value === "string") try { found = JSON.parse(value); } catch { return [block(value)]; }
  if (typeof found !== "object" || found === null || Array.isArray(found)) return [block(found)];
  return [block(Object.entries(found).map(([k, v]) => `${k}: ${pretty(v)}`).join("\n"))];
}
const toolCall = (name, value) => [make("div", "note", `Calls ${name}`), ...argumentsOf(value)];
const secret = (v) => `${count(v.length)} characters, encrypted: only the provider can read them`;

// A question of a decision call, and an answer to one.
function question(q) {
  const { type, name, instructions, choices, levels, ...other } = q;
  const found = [make("div", "note", `Question ${name ?? ""} · ${type}`)];
  for (const part of [instructions ?? []].flat())
    found.push(typeof part === "string" ? make("div", "text", part)
      : typeof part?.text === "string" ? make("div", "text", part.text) : file(part) ?? block(part));
  const options = choices ?? levels;
  if (options) found.push(block(options.map((o) =>
    `${o.value ?? o.label}${o.description ? `: ${o.description}` : ""}`).join("\n")));
  if (Object.keys(other).length) found.push(block(other));
  return found;
}
function answer(a) {
  const { type, name, probabilities, ...other } = a;
  const lines = Object.entries(other).map(([k, v]) => `${k}: ${pretty(v)}`);
  for (const p of probabilities ?? []) lines.push(`  ${p.label ?? p.value}: ${p.probability}`);
  return [make("div", "note", `Answer ${name ?? ""} · ${type}`), block(lines.join("\n"))];
}

// The content of one part of the history, for the four APIs. Each form that the
// page does not know shows as JSON, so nothing stays hidden.
function content(item) {
  const found = [];
  const other = { ...item };
  const take = (name) => { const v = other[name]; delete other[name]; return v; };
  for (const label of ["role", "id", "status", "phase", "logprobs", "index", "call_id", "tool_call_id",
    "tool_use_id", "cache_control", "signature", "caller", "format"]) delete other[label];
  const type = take("type");
  if (!type && Array.isArray(other.questions)) found.push(...take("questions").flatMap(question));
  else if (!type && Array.isArray(other.answers)) found.push(...take("answers").flatMap(answer));
  else if (type === "reasoning" || type === "thinking") {
    const text = [other.summary, other.content].flat().map((p) => p?.text).filter(Boolean).join("\n\n") || other.thinking;
    const hidden = other.encrypted_content;
    ["summary", "content", "thinking", "encrypted_content"].forEach(take);
    if (text) found.push(fold("Reasoning", () => make("div", "text", text), true));
    if (hidden) found.push(make("div", "note", `Reasoning: ${secret(hidden)}`));
    if (!text && !hidden) found.push(make("div", "note", "Reasoning, with no text"));
  } else if (type === "redacted_thinking") {
    found.push(make("div", "note", `Reasoning: ${secret(take("data") ?? "")}`));
  } else if (type === "function_call") {
    found.push(...toolCall(take("name"), take("arguments")));
  } else if (type === "tool_use") {
    found.push(...toolCall(take("name"), take("input")));
  } else if (type === "function_call_output") {
    found.push(...result(take("output")));
  } else if (type === "tool_result") {
    found.push(...result(take("content")));
    if (take("is_error")) found.unshift(make("div", "note bad", "The tool failed"));
  } else if (item.role === "tool") {
    take("name"); found.push(...result(take("content")));
  } else {
    const thought = take("reasoning") ?? take("reasoning_content");
    if (thought) found.push(fold("Reasoning", () => make("div", "text", thought), true));
    for (const part of [take("content") ?? [], take("text") ?? []].flat()) {
      if (typeof part === "string") found.push(make("div", "text", part));
      else if (typeof part?.text === "string") {
        found.push(make("div", "text", part.text));
        if (part.annotations?.length) found.push(block(part.annotations));
      } else if (file(part)) found.push(file(part));
      else if (item.role && part?.type) found.push(...content(part));
      else found.push(block(part));
    }
    for (const call of take("tool_calls") ?? [])
      found.push(...(call.function ? toolCall(call.function.name, call.function.arguments) : [block(call)]));
    for (const each of take("reasoning_details") ?? [])
      if (each.data || each.signature) found.push(make("div", "note",
        each.data ? `Reasoning: ${secret(each.data)}` : "The reasoning has a signature of the provider"));
      else if (!thought) found.push(block(each));
    if (type && !["message", "text"].includes(type)) other.type = type;
  }
  for (const [k, v] of Object.entries(other))
    if (v === null || v === "" || (Array.isArray(v) && !v.length)) delete other[k];
  if (Object.keys(other).length) found.push(block(other));
  return found;
}
// An image or a PDF: the recorder gives its address in place of its data.
function file(part) {
  const url = [part?.image_url?.url, part?.image_url, part?.file?.file_data, part?.file_data, part?.source?.data]
    .find((v) => typeof v === "string" && v.startsWith("/api/files/"));
  if (!url) return null;
  const image = /image/.test(part.type), box = make("a");
  box.href = url; box.target = "_blank";
  const inner = make(image ? "img" : "span", "", image ? undefined : "Open the PDF");
  if (image) { inner.src = url; inner.alt = "The image that the model saw"; }
  box.append(inner);
  return box;
}
const result = (v) => {
  const parts = Array.isArray(v) ? v : [v];
  return parts.map((p) => file(p) ?? block(p?.text ?? p ?? ""));
};

function kind(item) {
  const type = item.type, inner = Array.isArray(item.content) ? item.content[0]?.type : null;
  if (type === "function_call_output" || item.role === "tool" || inner === "tool_result") return "Tool result";
  if (item.role === "user") return "User";
  if (item.questions) return "Questions";
  if (item.role === "system" || item.role === "developer") return "Instructions";
  return "Model";
}

function drawItem({ item, by, rewritten }) {
  const who = kind(item);
  const box = make("div", `part${who === "User" ? " user" : ""}${rewritten ? " rewritten" : ""}`);
  const line = make("div", "who");
  const notes = [who];
  if (by === "program") notes.push("written by the agent program, not by the model");
  if (rewritten) notes.push("not like this in the chat before");
  line.append(make("span", "", notes.join(" · ")));
  const json = make("button", "link", "JSON");
  json.onclick = () => {
    const old = box.querySelector(":scope > pre.json");
    old ? old.remove() : box.append(make("pre", "json", pretty(item)));
  };
  line.append(json);
  box.append(line);
  if (who === "Instructions") box.append(fold(`${count(pretty(item.content).length)} characters`, () => content(item)));
  else box.append(...content(item));
  return box;
}

function drawCall(call) {
  const u = call.usage ?? {};
  const cached = u.input_tokens_details?.cached_tokens ?? u.prompt_tokens_details?.cached_tokens ?? u.cache_read_input_tokens;
  const live = call.seconds === null, failed = !live && !call.complete;
  const facts = call.gone ? "its record is gone" : live ? "the model answers now"
    : [failed && (call.status >= 400 ? `failed (${call.status})` : "stopped before its end"),
      `${count(u.input_tokens ?? u.prompt_tokens)} tokens in${cached ? ` (${count(cached)} cached)` : ""}`,
      `${count(u.output_tokens ?? u.completion_tokens)} out`, `${call.seconds} s`].filter(Boolean).join(", ");
  const settings = call.settings ?? {}; // A call whose record is gone has none.
  const effort = settings.reasoning?.effort ?? settings.reasoning_effort;
  const box = make("div");
  const whole = `/api/calls/${state.agent}/${call.number}`;
  const head = fold(`Call ${call.number + 1}${call.model ? ` · ${call.model.split("/").pop()}` : ""}${effort ? ` · ${effort}` : ""} · ${facts}`, () => {
    const inner = make("div", "inner");
    if (call.gone) return [make("div", "note", "Its settings, whole request and whole response are gone.")];
    inner.append(make("h4", "", "The settings of this call"), block(settings));
    for (const name of ["request", "response"]) inner.append(fold(`The whole ${name}, as it was`, () => {
      const pre = make("pre", "", "…");
      fetch(whole).then((r) => r.ok ? r.json() : { [name]: "This call is gone." }).then((d) => { pre.textContent = indented(d[name]); });
      return pre;
    }));
    return inner;
  });
  head.classList.add("call"); if (failed) head.classList.add("bad");
  box.append(head);
  if (failed) box.append(make("div", "note", "This answer is not a part of the history."));
  if (call.error) box.append(make("pre", "bad", pretty(call.error)));
  for (const item of call.output) box.append(drawItem({ item, by: "model" }));
  if (call.dropped) box.append(make("div", "note", `The agent did not send this field back to the model: ${call.dropped.join(", ")}`));
  return box;
}

function drawHead(head) {
  const box = make("div");
  const text = head.instructions;
  if (text) box.append(fold(`Instructions · ${count(pretty(text).length)} characters`, () =>
    Array.isArray(text) ? text.map((p) => make("pre", "", p.text ?? pretty(p))) : block(text)));
  box.append(fold(`Tools · ${head.tools.length}`, () => head.tools.map((tool) => {
    const name = tool.name ?? tool.function?.name ?? tool.type;
    return fold(name, () => block(tool));
  })));
  return box;
}

function drawLinks({ text, links }) {
  const box = make("div", "fork");
  box.append(text);
  links.forEach(([name, fork]) => box.append(" ", link(name, fork)));
  return box;
}

function draw() {
  const entries = [];
  if (chat) {
    if (chat.parent !== null) entries.push(["parent", {
      text: `The history was rewritten here: ${chat.why.join(", ") || "it goes on from an earlier place"}.`
        + (chat.parent_gone ? " The record of the chat before that is gone." : ""),
      links: chat.parent_gone ? [] : [["See the chat before that", chat.parent]] }, drawLinks]);
    entries.push(["head", chat.head, drawHead]);
    chat.rows.forEach((r, i) => entries.push([`row-${i}`, r, r.type === "call" ? drawCall : drawItem]));
    chat.children.forEach((c) => entries.push([`child-${c.number}`, {
      text: `Chat ${c.number + 1} started from this one: ${c.why.join(", ") || "it goes on from an earlier place"}.`,
      links: [["Go to it", c.number]] }, drawLinks]));
  }
  const main = document.querySelector("main");
  const now = JSON.stringify([state.agent, chat?.number]);
  const low = now !== shown || main.scrollHeight - main.scrollTop - main.clientHeight < 80;
  if (now !== shown) { rows.forEach(([e]) => e.remove()); rows.clear(); shown = now; }
  const keys = new Set(entries.map((e) => e[0]));
  for (const [key, [element]] of rows) if (!keys.has(key)) { element.remove(); rows.delete(key); }
  let last = null;
  for (const [key, data, drawer] of entries) {
    const text = JSON.stringify(data);
    let row = rows.get(key);
    if (!row || row[1] !== text) {
      let element;
      // A form that breaks the drawing shows as JSON.
      try { element = drawer(data); } catch { element = block(data); }
      if (row) row[0].replaceWith(element);
      rows.set(key, row = [element, text]);
    }
    const next = last ? last.nextSibling : $("chat").firstChild;
    if (next !== row[0]) $("chat").insertBefore(row[0], next);
    last = row[0];
  }
  if (low) main.scrollTop = main.scrollHeight;
}

const nameOf = (a) => a.name ?? (a.id === "unknown" ? "No known agent" : a.id.slice(0, 8));

function options(id, wanted, value) {
  // Keep the element when nothing changed: the person can have the list open.
  const text = JSON.stringify(wanted);
  if ($(id).dataset.text !== text) {
    $(id).dataset.text = text;
    $(id).replaceChildren(...wanted.map(([v, name]) => new Option(name, v)));
  }
  $(id).value = value;
}

function drawTop() {
  const agent = state.agents.find((a) => a.id === state.agent);
  options("agents", state.agents.map((a) => [a.id, `${nameOf(a)} · ${count(a.calls)} calls`]), state.agent);
  options("forks", [["", "The newest"], ...state.forks.map((f) =>
    [String(f.number), `${f.number + 1} · ${f.calls} calls${f.text ? ` · ${f.text}` : ""}`])], String(place().fork ?? ""));
  $("status").textContent = !agent ? "no calls yet"
    : `${agent.live ? "a model answers now" : "ready"} · ${count(agent.tokens)} tokens`;
  const notes = [];
  if (!agent) notes.push("No agent called a model yet. Write to an agent, and its calls show here.");
  if (agent?.id === "unknown") notes.push("These calls do not name an agent. A program that an agent wrote can make them.");
  if (agent?.gone) notes.push(`The oldest ${count(agent.gone)} calls of this agent are gone. The record holds the newest ${count(Math.round(state.limit / 2 ** 20))} MiB of all calls.`);
  if (agent && !chat) notes.push("This chat is gone, or it never was here. Select another one.");
  if (state.faults) notes.push(`The record had ${count(state.faults)} faults, so it is not complete. The calls went on.`);
  $("notes").replaceChildren(...notes.map((n) => make("div", "note", n)));
}

async function refresh() {
  try {
    const at = location.hash, { agent, fork } = place();
    const query = new URLSearchParams({ seen });
    if (agent !== null) query.set("agent", agent);
    if (fork !== null) query.set("fork", fork);
    const answer = await fetch(`/api/state?${query}`);
    if (!answer.ok) throw new Error("no state");
    const found = await answer.json();
    if (at !== location.hash) return;
    state = found;
    // Stay with the first agent: more than one can work at the same time.
    if (agent === null && state.agents.length) history.replaceState(null, "", address(state.agent, null));
    if ("chat" in state) { chat = state.chat; seen = state.version; draw(); }
    drawTop();
  } catch { $("status").textContent = "the playground does not answer"; }
}

async function follow() {
  await refresh();
  setTimeout(follow, 500);
}

window.onhashchange = () => { seen = ""; refresh(); };
$("agents").onchange = (e) => { location.hash = address(e.target.value, null); };
$("forks").onchange = (e) => { location.hash = address(state.agent, e.target.value === "" ? null : Number(e.target.value)); };
follow();
