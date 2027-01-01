"use strict";
const $ = (id) => document.getElementById(id);
let key = "", config = null, documents = [], timer = null, replacing = null, problems = [], rows = new Map();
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
  const error = new Error(typeof detail === "string" && detail ? detail : `The request failed (${r.status}).`);
  error.status = r.status;
  if (r.status === 401) showLogin();
  throw error;
}

// Read out by screen readers. Cleared first, so the same message is read twice if it happens twice.
function announce(text) {
  $("announce").textContent = "";
  setTimeout(() => { $("announce").textContent = text; }, 50);
}

function showLogin() {
  for (const id of ["ask", "docs"]) $(id).hidden = true;
  $("login").hidden = false;
  if (config) $("login-error").textContent = "Your access key is no longer accepted. Enter it again.";
  $("key").focus();
}

function show(tab) {
  if (!config) return;
  $("login").hidden = true;
  for (const name of ["ask", "docs"]) {
    $(name).hidden = name !== tab;
    $("tab-" + name).setAttribute("aria-pressed", name === tab);
  }
}

async function start() {
  config = await (await api("/config")).json();
  $("limits").textContent = `PDF, Word, Excel, PowerPoint, text, web pages, code and images, up to ${config.max_upload_mb} MB at a time`;
  $("modes").hidden = !config.llm;
  if (!config.llm) document.querySelector('[name=mode][value=search]').checked = true;
  setMode();
  await refresh();
  show(documents.length ? "ask" : "docs");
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
  $("empty").textContent = $("thread").childElementCount ? ""
    : !documents.length ? "Add a document first, then ask about it here."
    : config.llm ? "Answers come only from your documents, with the passages they rely on. Search shows matching passages without an answer."
    : "No answer model is set up, so you can search for passages but not ask for answers.";
  drawList();
  const done = documents.filter((d) => before.has(d.id) && isBusy(before.get(d.id)) && !isBusy(d));
  if (done.length) tell([...done.map((d) => (d.status === "ready" ? `${d.filename} is ready.` : `${d.filename} failed.`)), ...problems].join(" "),
    problems.length > 0 || done.some((d) => d.status === "failed"));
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

async function remove(d) {
  $("confirm-text").textContent = `Delete "${d.filename}"? Its passages will no longer be searchable.`;
  $("confirm").returnValue = "";
  $("confirm").showModal();
  await new Promise((done) => $("confirm").addEventListener("close", done, { once: true }));
  if ($("confirm").returnValue !== "yes") return;
  await api(`/documents/${d.id}`, { method: "DELETE" });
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

// ---------- questions ----------
function openSource(article, n) {
  const box = article.querySelector(`[data-source="${n}"]`);
  if (!box) return;
  box.open = true;
  box.scrollIntoView({ block: "nearest" });
  box.querySelector("summary").focus();
}

function answerText(article, text) {
  return el("p", { className: "answer" }, ...text.split(/(\[\d+\])/).map((part) => {
    const m = /^\[(\d+)\]$/.exec(part);
    return m ? el("button", { type: "button", className: "cite", textContent: m[1], ariaLabel: `Show source ${m[1]}`,
      onclick: () => openSource(article, m[1]) }) : part;
  }));
}

const SCORES = { vector: "vector", keyword: "keyword", fused: "combined", rerank: "reranking" };
const scoreText = (scores) => Object.entries(scores || {}).map(([k, v]) => `${SCORES[k] || k} ${v}`).join(", ");
const pages = (s) => (s.page_start == null ? "" : s.page_end == null || s.page_end === s.page_start ? String(s.page_start) : `${s.page_start} to ${s.page_end}`);

const parentPages = (s) => pages({ page_start: s.parent_page_start, page_end: s.parent_page_end });
const onPages = (p) => (p ? `, ${p.includes(" to ") ? "pages" : "page"} ${p}` : "");

const passageParts = (s, forAnswer = false) => [
  s.parent_text && el("p", { className: "small", textContent: `Matched passage${onPages(pages(s))}` }),
  el("p", { className: "passage", textContent: s.text }),
  s.parent_text && s.parent_text !== s.text && el("details", {},
    el("summary", { textContent: `${forAnswer ? "Show all the text the model read" : "Show the surrounding text"}${onPages(parentPages(s))}` }),
    el("p", { className: "passage", textContent: s.parent_text })),
  facts([["Document", s.filename], ["Page", pages(s)], ["Section", s.section],
    ["Position", s.start == null ? "" : `characters ${s.start} to ${s.end}`], ["Scores", scoreText(s.scores)]])];

function sourceBox(s, { cited = true, preview = false, forAnswer = false } = {}) {
  const act = (label, run) => el("button", { type: "button", textContent: label, onclick: () => {
    box.querySelector(":scope > .error")?.remove();
    run().catch((e) => alertIn(box, e));
  } });
  const canOpen = VIEWABLE.includes(extension(s.filename));
  const box = el("details", {},
    el("summary", {}, `${s.number}. ${s.location}${cited ? "" : " (not cited)"}`, preview && el("span", { className: "preview", textContent: s.text })),
    ...passageParts(s, forAnswer),
    el("div", { className: "row" },
      canOpen && act(s.page_start != null && extension(s.filename) === "pdf" ? `Open at page ${s.page_start}` : "Open", () => openFile(s.document_id, s.page_start)),
      act("Download", () => download(s.document_id, s.filename))));
  box.dataset.source = s.number;
  return box;
}

const alertIn = (node, e) => node.append(el("p", { className: "error", textContent: e.message, role: "alert" }));

const TIMINGS = { embed_query: "query embedding", vector_search: "vector search", keyword_search: "keyword search" };

// Shows what the response contains. Search has no answer, and any step can be switched off on the server.
function steps(r, question) {
  const t = r.timings_ms || {}, d = r.debug || {}, found = r.sources || r.results || [];
  const item = (title, ...body) => el("li", {}, el("strong", { textContent: title }), " ", ...body);
  const more = (title, text) => text && el("details", {}, el("summary", { textContent: title }), el("pre", { textContent: text }));
  const known = ["rerank", "generation", "total"];
  const searches = Object.entries(t).filter(([k]) => !known.includes(k)).map(([k, v]) => `${TIMINGS[k] || k.replaceAll("_", " ")} ${v} ms`);
  const usage = r.usage || {};
  return el("details", { open: true, className: "how" },
    el("summary", { textContent: (r.answer == null ? "How this was found" : "How this was answered") + (t.total == null ? "" : `, ${t.total} ms`) }),
    el("ol", { className: "steps" },
      item("Question", d.query || question),
      item("Search", [d.mode, ...searches].filter(Boolean).join(", ") || "no timings given"),
      d.candidates && item("Passages found", String(d.candidates.length), ...d.candidates.map((c) => el("details", {},
        el("summary", {}, `${c.number}. ${c.location}`, el("span", { className: "small", textContent: scoreText(c.scores) })), ...passageParts(c)))),
      item("Reranking", t.rerank == null ? "not used" : `${t.rerank} ms`),
      r.answer == null ? item("Results", plural(found.length, "passage"))
        : item("Sent to the model", plural(found.length, "passage"), more("Instructions", d.system_prompt), more("Passages and question", d.prompt)),
      r.answer != null && item("Answer", [r.model, t.generation != null && `${t.generation} ms`, usage.input_tokens != null && `${usage.input_tokens} tokens in`,
        usage.output_tokens != null && `${usage.output_tokens} tokens out`].filter(Boolean).join(", "), more("Before checks", d.raw_answer)),
      r.citations && item("Citations checked", r.citations.length ? `valid: ${r.citations.join(", ")}` : "none valid")));
}

const mode = () => document.querySelector("[name=mode]:checked").value;

function setMode() {
  const asking = mode() === "ask";
  $("send").textContent = asking ? "Ask" : "Search";
  $("question-label").textContent = asking ? "Question" : "Search for";
  $("question").placeholder = asking ? "Ask a question about your documents" : "Find passages in your documents";
}

async function ask(question) {
  const asking = mode() === "ask", waiting = el("p", { className: "muted", textContent: asking ? "Searching your documents and writing an answer…" : "Searching your documents…" });
  const article = el("article", {}, el("h2", { textContent: question }), waiting);
  $("thread").append(article);
  $("empty").textContent = "";
  article.scrollIntoView({ block: "start" });
  announce(waiting.textContent);
  $("send").ariaDisabled = "true";
  const wantSteps = $("debug").checked;
  const body = { question, debug: wantSteps, document_ids: $("scope").value ? [$("scope").value] : [], file_types: $("type").value ? [$("type").value] : [] };
  try {
    const r = await (await api(asking ? "/ask" : "/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
    waiting.remove();
    const sources = r.sources || r.results || [], warnings = r.warnings || [];
    const headline = sources.length ? `${plural(sources.length, "passage")} found, best first` : "No matching passages. Try other words, or widen the file type and document.";
    article.append(asking ? answerText(article, r.answer) : el("p", { className: "muted", textContent: headline }));
    article.append(...warnings.map((w) => el("p", { className: "note", textContent: w })));
    if (asking && sources.length) article.append(el("h3", { textContent: "Sources" }));
    article.append(...sources.map((s) => sourceBox(s, { cited: !asking || (r.citations || []).includes(s.number), preview: !asking, forAnswer: asking })));
    if (wantSteps) article.append(steps(r, question));
    announce([asking ? `Answer: ${r.answer}` : headline, ...warnings].join(". "));
  } catch (e) {
    waiting.remove();
    alertIn(article, e);
    if (!$("question").value) $("question").value = question;
  } finally { $("send").ariaDisabled = "false"; }
}

// ---------- events ----------
$("tab-ask").onclick = () => show("ask");
$("tab-docs").onclick = () => show("docs");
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
