"use strict";
const $ = (id) => document.getElementById(id);
let key = "", config = null, documents = [], timer = null, replacing = null;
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

function showLogin() {
  for (const id of ["ask", "docs"]) $(id).hidden = true;
  $("login").hidden = false;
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
  $("limits").textContent = `PDF, Word, Excel, PowerPoint, text, web pages, code and images, up to ${config.max_upload_mb} MB`;
  await refresh();
  show(documents.length ? "ask" : "docs");
}

// ---------- documents ----------
const STATUS = { queued: "Waiting", processing: "Processing", ready: "Ready", failed: "Failed" };

async function refresh() {
  documents = await (await api("/documents")).json();
  $("doc-count").textContent = documents.length || "";
  const chosen = $("scope").value;
  $("scope").replaceChildren(el("option", { value: "", textContent: "All documents" }),
    ...documents.filter((d) => d.chunk_count).map((d) => el("option", { value: d.id, textContent: d.filename })));
  $("scope").value = documents.some((d) => d.id === chosen) ? chosen : "";
  $("empty").textContent = $("thread").childElementCount ? ""
    : !documents.length ? "Add a document first, then ask about it here."
    : config.llm ? "Answers come only from your documents, with the passages they rely on."
    : "No answer model is set up, so questions return matching passages.";
  $("list").replaceChildren(...documents.map(row));
  clearTimeout(timer);
  if (documents.some((d) => ["queued", "processing"].includes(d.status))) timer = setTimeout(() => refresh().catch(() => {}), 1500);
}

function row(d) {
  const busy = ["queued", "processing"].includes(d.status);
  const stale = d.status === "ready" && config.embedding && d.embedding !== config.embedding.signature;
  const act = (label, run, cls = "") => el("button", { type: "button", textContent: label, className: cls, disabled: busy,
    onclick: (e) => { e.target.disabled = true; run().catch(note).finally(() => { e.target.disabled = false; }); } });
  return el("li", {},
    el("strong", { textContent: d.filename }),
    el("span", { className: d.status === "failed" ? "error" : "muted",
      textContent: [STATUS[d.status], `${d.chunk_count} passages`, d.version > 1 ? `version ${d.version}` : ""].filter(Boolean).join(", ") }),
    d.error && el("p", { className: "note", textContent: d.error + (d.chunk_count ? " The previous version is still searchable." : "") }),
    stale && el("p", { className: "note", textContent: "Indexed with a different embedding model. Re-index it for better search." }),
    ...d.warnings.map((w) => el("p", { className: "small", textContent: w })),
    el("div", { className: "row" },
      act("Download", () => download(d.id, d.filename)),
      act("Re-index", async () => { await api(`/documents/${d.id}/reindex`, { method: "POST" }); await refresh(); }),
      act("Replace", async () => { replacing = d.id; $("replace-file").click(); }),
      act("Delete", () => remove(d), "danger")));
}

function note(e) { $("upload-note").textContent = e.message; $("upload-note").className = "error"; }

async function download(id, name) {
  const url = URL.createObjectURL(await (await api(`/documents/${id}/file`)).blob());
  el("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

async function remove(d) {
  $("confirm-text").textContent = `Delete "${d.filename}"? Its passages will no longer be searchable.`;
  $("confirm").returnValue = "";
  $("confirm").showModal();
  await new Promise((done) => $("confirm").addEventListener("close", done, { once: true }));
  if ($("confirm").returnValue !== "yes") return;
  await api(`/documents/${d.id}`, { method: "DELETE" });
  await refresh();
}

async function upload(files) {
  if (!files.length) return;
  const body = new FormData();
  for (const f of files) body.append("files", f);
  $("upload-note").className = "muted";
  $("upload-note").textContent = `Uploading ${files.length} file${files.length > 1 ? "s" : ""}…`;
  try {
    const results = await (await api("/documents", { method: "POST", body })).json();
    const problems = results.filter((r) => r.status !== "queued")
      .map((r) => `${r.filename}: ${r.status === "duplicate" ? "already added" : r.error}`);
    $("upload-note").textContent = problems.join(". ");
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

function sourceBox(s, cited) {
  const scores = Object.entries(s.scores).map(([k, v]) => `${k} ${v}`).join(", ");
  const box = el("details", {}, el("summary", { textContent: `${s.number}. ${s.location}${cited ? "" : " (not cited)"}` }),
    el("p", { className: "passage", textContent: s.text }),
    el("p", { className: "small", textContent: `Scores: ${scores}` }),
    el("button", { type: "button", textContent: "Download original", onclick: () => download(s.document_id, s.filename).catch((e) => alertIn(box, e)) }));
  box.dataset.source = s.number;
  return box;
}

const alertIn = (node, e) => node.append(el("p", { className: "error", textContent: e.message, role: "alert" }));

function steps(r) {
  const t = r.timings_ms, ms = (k) => (t[k] == null ? "not used" : `${t[k]} ms`), d = r.debug;
  const item = (title, ...body) => el("li", {}, el("strong", { textContent: title + " " }), ...body);
  return el("details", { open: true }, el("summary", { textContent: `How this was answered, ${t.total} ms` }), el("ol", { className: "steps" },
    item("Question", d.query),
    item("Search", `query embedding ${ms("embed_query")}, vector ${ms("vector_search")}, keyword ${ms("keyword_search")}`),
    item("Candidates", `${d.candidates.length} found`, el("pre", { textContent: d.candidates.map((c) =>
      `${c.number}. ${c.location}  ${JSON.stringify(c.scores)}`).join("\n") })),
    item("Reranking", ms("rerank")),
    item("Context", `${r.sources.length} passages sent`, el("pre", { textContent: d.prompt || "Nothing was sent: no passage matched." })),
    item("Answer", `${r.model}, ${ms("generation")}, tokens in ${r.usage.input_tokens ?? "unknown"}, out ${r.usage.output_tokens ?? "unknown"}`,
      el("pre", { textContent: d.raw_answer || "" })),
    item("Citations checked", r.citations.length ? r.citations.join(", ") : "none valid")));
}

async function ask(question) {
  const article = el("article", {}, el("h2", { textContent: question }), el("p", { className: "muted", textContent: "Searching your documents…" }));
  $("thread").append(article);
  $("empty").textContent = "";
  article.scrollIntoView({ block: "start" });
  $("send").disabled = true;
  const body = { question, debug: $("debug").checked, document_ids: $("scope").value ? [$("scope").value] : [] };
  try {
    const path = config.llm ? "/ask" : "/search";
    const r = await (await api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
    article.lastChild.remove();
    const sources = r.sources || r.results;
    if (config.llm) article.append(answerText(article, r.answer));
    else article.append(el("p", { textContent: sources.length ? "Best matching passages:" : "No matching passages." }));
    article.append(...r.warnings.map((w) => el("p", { className: "note", textContent: w })));
    article.append(...sources.map((s) => sourceBox(s, !config.llm || r.citations.includes(s.number))));
    if (r.debug) article.append(steps(r));
  } catch (e) {
    article.lastChild.remove();
    alertIn(article, e);
    if (!$("question").value) $("question").value = question;
  } finally { $("send").disabled = false; }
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
  try { await api(`/documents/${replacing}`, { method: "PUT", body }); await refresh(); } catch (err) { note(err); }
};
for (const type of ["dragover", "dragleave", "drop"]) $("drop").addEventListener(type, (e) => {
  e.preventDefault();
  $("drop").classList.toggle("over", type === "dragover");
  if (type === "drop") upload([...e.dataTransfer.files]);
});
$("ask-form").onsubmit = (e) => {
  e.preventDefault();
  const question = $("question").value.trim();
  if (!question || $("send").disabled) return;
  $("question").value = "";
  ask(question);
};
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
start().catch((e) => { if (e.status !== 401) { showLogin(); $("login-error").textContent = e.message; } });
