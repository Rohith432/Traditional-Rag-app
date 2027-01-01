"use strict";
const $ = (id) => document.getElementById(id);
let key = "", person = null, config = null, documents = [], timer = null, replacing = null, problems = [], rows = new Map();
try { key = sessionStorage.getItem("key") || ""; } catch { /* storage can be blocked */ }

// Text is always set through textContent: answers, file names and passages are untrusted.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null && c !== false));
  return node;
}

async function api(path, options = {}) {
  let r;
  try {
    r = await fetch("api" + path, { ...options, headers: { Authorization: `Bearer ${key}`, ...options.headers } });
  } catch {
    throw new Error("The server could not be reached. Check your connection and try again.");
  }
  if (r.ok) return r;
  let detail = "";
  try { detail = (await r.json()).detail; } catch { /* no JSON body */ }
  throw Object.assign(failure(r.status, detail), { problem: /problem\+json/.test(r.headers.get("Content-Type")) });
}

function failure(status, detail) {
  if (status === 401) showLogin();
  return Object.assign(new Error(typeof detail === "string" && detail ? detail : `The request failed (${status}).`), { status });
}

// Read out by screen readers. Cleared first, so the same message is read twice if it happens twice.
function announce(text) {
  $("announce").textContent = "";
  setTimeout(() => { $("announce").textContent = text; }, 50);
}

function showLogin() {
  for (const id of ["ask", "saved", "docs"]) $(id).hidden = true;
  $("login").hidden = false;
  if (config) $("login-error").textContent = "Your access key is no longer accepted. Enter it again.";
  $("key").focus();
}

// Wide screens show the conversations beside the answer. Elsewhere they are a view of their own.
const wide = matchMedia("(min-width: 64rem)");
let view = "ask";

function show(tab) {
  if (!config) return;
  view = tab === "saved" && wide.matches ? "ask" : tab;
  $("login").hidden = true;
  const offered = config.llm || conversations.length > 0;
  $("ask").hidden = view !== "ask";
  $("docs").hidden = view !== "docs";
  $("saved").hidden = !offered || (view !== "saved" && !(wide.matches && view === "ask"));
  $("saved").setAttribute("role", view === "saved" ? "main" : "complementary");
  $("tab-saved").hidden = !offered || wide.matches;
  for (const name of ["ask", "saved", "docs"]) $("tab-" + name).setAttribute("aria-pressed", String(name === view));
}

async function start() {
  config = await (await api("/config")).json();
  $("limits").textContent = `PDF, Word, Excel, PowerPoint, text, web pages, code and images, up to ${config.max_upload_mb} MB at a time`;
  $("modes").hidden = !config.llm;
  if (!config.llm) document.querySelector('[name=mode][value=search]').checked = true;
  setMode();
  const last = remembered();
  reset();
  if (person !== null && person !== config.user) { // someone else signed in
    $("failed").replaceChildren();
    $("question").value = "";
  }
  person = config.user;
  await refresh();
  await loadConversations();
  const reopen = conversations.some((c) => c.id === last);
  show(documents.length || reopen ? "ask" : "docs");
  if (reopen) await openConversation(last, false);
}

// ---------- documents ----------
const STATUS = { queued: "Waiting", processing: "Processing", ready: "Ready", failed: "Failed" };
const KINDS = { pdf: "PDF", doc: "Word", docx: "Word", xlsx: "Excel", pptx: "PowerPoint", txt: "Text", md: "Markdown",
  html: "Web page", htm: "Web page", csv: "CSV", json: "JSON", xml: "XML" };
// Some browsers, mostly on phones, can only download a PDF.
const VIEWABLE = ["png", "jpg", "jpeg", "webp", ...(navigator.pdfViewerEnabled === false ? [] : ["pdf"])];
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const isBusy = (d) => ["queued", "processing"].includes(d.status);
const extension = (name) => (/\.([^.]+)$/.exec(name)?.[1] || "").toLowerCase();
const kind = (ext) => (KINDS[ext] ? `${KINDS[ext]} (.${ext})` : `.${ext}`);
const date = (seconds) => new Date(seconds * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const size = (n) => (n < 1024 ? plural(n, "byte") : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);

// Label and value pairs. Pairs without a value are left out.
function facts(pairs) {
  return el("dl", {}, ...pairs.filter(([, v]) => v != null && v !== "")
    .map(([k, v]) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v }))));
}

async function refresh() {
  clearTimeout(timer);
  const before = new Map(documents.map((d) => [d.id, d]));
  try {
    documents = await (await api("/documents")).json();
  } catch (e) {
    // Keep checking: one lost request must not leave a file shown as processing for ever.
    if (e.status !== 401 && documents.some(isBusy)) timer = setTimeout(() => refresh().catch(note), 5000);
    throw e;
  }
  $("doc-count").textContent = documents.length || "";
  const searchable = documents.filter((d) => d.chunk_count);
  fill($("type"), "All types", [...new Set(searchable.map((d) => extension(d.filename)))].sort().map((t) => [t, kind(t)]));
  fillScope();
  drawEmpty();
  drawList();
  const done = documents.filter((d) => before.has(d.id) && isBusy(before.get(d.id)) && !isBusy(d));
  if (done.length) tell([...done.map((d) => (d.status === "ready" ? `${d.filename} is ready.` : `${d.filename} failed.`)), ...problems].join(" "),
    problems.length > 0 || done.some((d) => d.status === "failed"));
  for (const id of before.keys()) if (!documents.some((d) => d.id === id)) withdraw(id, "deleted");
  for (const d of done) if (d.version > before.get(d.id).version) withdraw(d.id, "replaced");
  if (documents.some(isBusy)) timer = setTimeout(() => refresh().catch(note), 1500);
}

function fill(select, all, options) {
  const chosen = select.value;
  select.replaceChildren(...[["", all], ...options].map(([value, textContent]) => el("option", { value, textContent })));
  select.value = options.some(([v]) => v === chosen) ? chosen : "";
}

function fillScope() {
  const type = $("type").value;
  fill($("scope"), "All documents", documents.filter((d) => d.chunk_count && (!type || extension(d.filename) === type)).map((d) => [d.id, d.filename]));
}

// Only changed rows are rebuilt, and focus is put back, so progress updates do not interrupt anyone.
function drawList() {
  const active = document.activeElement, at = active.closest?.("#list li")?.dataset.id, action = active.dataset.action;
  const next = new Map();
  for (const d of documents) {
    const state = JSON.stringify(d), old = rows.get(d.id);
    if (old?.state === state) { next.set(d.id, old); continue; }
    const node = row(d);
    if (old) node.querySelector("details").open = old.node.querySelector("details").open;
    next.set(d.id, { state, node });
  }
  rows = next;
  const nodes = [...rows.values()].map((r) => r.node);
  if (nodes.length !== $("list").children.length || nodes.some((n, i) => n !== $("list").children[i])) $("list").replaceChildren(...nodes);
  if (at && document.activeElement !== active) rows.get(at)?.node.querySelector(`[data-action="${action}"]`)?.focus();
}

function row(d) {
  const busy = isBusy(d);
  const stale = d.status === "ready" && config.embedding && d.embedding !== config.embedding.signature;
  const act = (label, run, { cls = "", wait = false } = {}) => {
    const b = el("button", { type: "button", textContent: label, className: cls, ariaLabel: `${label} ${d.filename}`,
      onclick: async () => {
        if (b.ariaDisabled === "true") return;
        b.ariaDisabled = "true"; // not "disabled", which would drop keyboard focus
        try { await run(); } catch (e) { note(e); } finally { b.ariaDisabled = String(wait && busy); }
      } });
    b.ariaDisabled = String(wait && busy);
    b.dataset.action = label;
    return b;
  };
  const summary = el("summary", { textContent: "Details", ariaLabel: `Details of ${d.filename}` });
  summary.dataset.action = "Details";
  const node = el("li", {},
    el("strong", { textContent: d.filename }),
    el("span", { className: d.status === "failed" ? "error" : "muted",
      textContent: [STATUS[d.status] || d.status, d.chunk_count || d.status === "ready" ? plural(d.chunk_count, "passage") : ""].filter(Boolean).join(", ") }),
    busy && el("progress", { ariaLabel: `Processing ${d.filename}` }),
    busy && d.chunk_count > 0 && el("p", { className: "small", textContent: "The current version stays searchable until this finishes." }),
    d.error && el("p", { className: "note", textContent: d.error + (d.chunk_count ? ". The previous version is still searchable." : "") }),
    stale && el("p", { className: "note", textContent: `Indexed ${d.embedding ? "with a different" : "without an"} embedding model. Re-index it for better search.` }),
    ...d.warnings.map((w) => el("p", { className: "small", textContent: w })),
    el("details", {}, summary, facts([["Type", kind(extension(d.filename))], ["Size", size(d.size)], ["Added", date(d.created)],
      ["Updated", d.updated - d.created > 60 ? date(d.updated) : ""], ["Version", d.version],
      ["Embedding model", d.embedding ? d.embedding.split("|").slice(0, 2).join("/") : busy ? "" : "None, found by keyword only"]])),
    el("div", { className: "row" },
      VIEWABLE.includes(extension(d.filename)) && act("Open", () => openFile(d.id)),
      act("Download", () => download(d.id, d.filename)),
      act("Re-index", async () => { await api(`/documents/${d.id}/reindex`, { method: "POST" }); tell(`Re-indexing ${d.filename}.`); await refresh(); }, { wait: true }),
      act("Replace", async () => { replacing = d; $("replace-file").click(); }, { wait: true }),
      act("Delete", () => remove(d), { cls: "danger" })));
  node.dataset.id = d.id;
  return node;
}

function tell(text, failed = false) {
  $("upload-note").textContent = text;
  $("upload-note").className = failed ? "error" : "muted";
  announce(text);
}
function note(e) { tell(e.message, true); }

async function download(id, name) {
  const url = URL.createObjectURL(await (await api(`/documents/${id}/file`)).blob());
  el("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

// The file needs the access key, so it is fetched and shown from memory. Only types the server marks as
// PDF or image are opened: HTML and SVG could run script with this page's rights.
async function openFile(id, page) {
  const tab = window.open("", "_blank"); // opened before the wait, or the browser treats it as a pop-up
  if (!tab) throw new Error("The browser blocked the new tab. Allow pop-ups for this site, or use Download.");
  try {
    tab.opener = null;
    const blob = await (await api(`/documents/${id}/file`)).blob();
    if (blob.type !== "application/pdf" && !/^image\/(?!svg)[\w.+-]+$/.test(blob.type)) throw new Error("This file cannot be opened here. Use Download instead.");
    const url = URL.createObjectURL(blob);
    tab.location.replace(url + (page && blob.type === "application/pdf" ? `#page=${page}` : ""));
    setTimeout(() => URL.revokeObjectURL(url), 300000);
  } catch (e) { tab.close(); throw e; }
}

async function confirmed(text, yes = "Delete", no = "Keep it") {
  $("confirm-text").textContent = text;
  $("confirm-yes").textContent = yes;
  $("confirm-no").textContent = no;
  $("confirm").returnValue = "";
  $("confirm").showModal();
  await new Promise((done) => $("confirm").addEventListener("close", done, { once: true }));
  return $("confirm").returnValue === "yes";
}

async function remove(d) {
  if (!await confirmed(`Delete "${d.filename}"? Its passages will no longer be searchable, and saved answers that used it are removed.`)) return;
  await api(`/documents/${d.id}`, { method: "DELETE" });
  deleted.add(d.id);
  withdraw(d.id, "deleted");
  await refresh();
  tell(`Deleted ${d.filename}.`);
  $("upload-note").focus(); // the button that had focus is gone
}

async function upload(files) {
  if (!files.length) return;
  const body = new FormData();
  for (const f of files) body.append("files", f);
  problems = [];
  tell(`Uploading ${plural(files.length, "file")}…`);
  try {
    const results = await (await api("/documents", { method: "POST", body })).json();
    problems = results.filter((r) => r.status !== "queued")
      .map((r) => `${r.filename}: ${r.status === "duplicate" ? "already added" : r.error}.`);
    const added = results.length - problems.length;
    tell([added && `Added ${plural(added, "file")}. ${added === 1 ? "It" : "Each"} can be searched once it is ready.`, ...problems].filter(Boolean).join(" "), problems.length > 0);
    // Known as waiting, so a file that finishes before the next look is still reported.
    documents.push(...results.filter((r) => r.status === "queued").map((r) => ({ id: r.id, status: "queued" })));
    await refresh();
  } catch (e) { note(e); }
}

// ---------- events ----------
$("tab-ask").onclick = () => show("ask");
$("tab-docs").onclick = () => show("docs");
$("tab-saved").onclick = () => show("saved");
wide.onchange = () => { if ($("login").hidden) show(view); };
for (const b of document.querySelectorAll(".new")) b.onclick = newConversation;
$("delete-all").onclick = deleteAll;
$("files").onchange = (e) => { upload([...e.target.files]); e.target.value = ""; };
$("replace-file").onchange = async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  tell(`Replacing ${replacing.filename}…`);
  try {
    await api(`/documents/${replacing.id}`, { method: "PUT", body });
    tell(`Replacing ${replacing.filename} with ${file.name}. The old version stays searchable until the new one is ready.`);
    await refresh();
  } catch (err) { note(err); }
};
for (const type of ["dragover", "dragleave", "drop"]) $("drop").addEventListener(type, (e) => {
  e.preventDefault();
  $("drop").classList.toggle("over", type === "dragover");
  if (type === "drop") upload([...e.dataTransfer.files]);
});
$("ask-form").onsubmit = (e) => {
  e.preventDefault();
  const question = $("question").value.trim();
  if (!question || $("send").ariaDisabled === "true") return;
  $("question").value = "";
  ask(question);
};
$("modes").onchange = setMode;
$("type").onchange = fillScope;
$("question").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && matchMedia("(pointer: fine)").matches) { e.preventDefault(); $("ask-form").requestSubmit(); }
};
$("login").onsubmit = async (e) => {
  e.preventDefault();
  key = $("key").value.trim();
  $("login-error").textContent = "";
  try { await start(); $("key").value = ""; try { sessionStorage.setItem("key", key); } catch { /* keep in memory */ } }
  catch (err) { $("login-error").textContent = err.status === 401 ? "That key was not accepted." : err.message; }
};
start().catch((e) => { showLogin(); $("login-error").textContent = e.status !== 401 ? e.message : key ? "Your access key is no longer accepted. Enter it again." : ""; });
