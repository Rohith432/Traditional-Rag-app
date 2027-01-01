"use strict";
// Asking, and the saved conversations. Loaded before app.js, which has el(), api() and the shared helpers.

// The open conversation. An answer that arrives after another one was opened still belongs to its own.
let conversations = [], thread = { id: null, busy: false };

function remembered() {
  try { return sessionStorage.getItem("conversation"); } catch { return null; }
}
function remember(id) {
  try {
    if (id) sessionStorage.setItem("conversation", id);
    else sessionStorage.removeItem("conversation");
  } catch { /* storage can be blocked */ }
}

function drawEmpty() {
  const empty = !$("thread").childElementCount;
  $("new-row").hidden = empty || !config.llm;
  $("empty").textContent = !empty ? ""
    : thread.busy ? "Opening the conversation…"
    : !documents.length ? "Add a document first, then ask about it here."
    : config.llm ? "Answers come only from your documents, with the passages they rely on. Search shows matching passages without an answer."
    : "No answer model is set up, so you can search for passages but not ask for answers.";
}

function setBusy(here, busy) {
  here.busy = busy;
  $("send").ariaDisabled = String(thread.busy);
}

function reset(id = null) {
  thread = { id, busy: false };
  $("saved-note").textContent = "";
  $("thread").replaceChildren();
  setBusy(thread, false);
  drawEmpty();
}

// ---------- questions ----------
const mode = () => document.querySelector("[name=mode]:checked").value;

function setMode() {
  const asking = mode() === "ask";
  $("send").textContent = asking ? "Ask" : "Search";
  $("question-label").textContent = asking ? "Question" : "Search for";
  $("question").placeholder = asking ? "Ask a question about your documents" : "Find passages in your documents";
}

const choices = () => ({ document_ids: $("scope").value ? [$("scope").value] : [], file_types: $("type").value ? [$("type").value] : [] });

function turn(question) {
  return el("article", {}, el("h2", { textContent: question, tabIndex: -1 }));
}

function drawAnswer(article, r, question, chosen) {
  article.append(...answerParts(r, question, () => ask(question, { chosen, fresh: true })));
  article.dataset.documents = [...new Set(r.machine.sources.map((s) => s.document_id))].join(" ");
}

function drawRemoved(article, why) {
  const reason = why === "replaced" ? "a document it used was replaced with another version" : "a document it used was deleted";
  const question = article.querySelector("h2");
  article.replaceChildren(question, el("p", { className: "muted", textContent: `This answer was removed because ${reason}.` }),
    el("div", { className: "row tools" }, el("button", { type: "button", textContent: "Ask again", onclick: () => ask(question.textContent, { fresh: true }) })));
  delete article.dataset.documents;
}

// The server removes the text of a deleted or replaced document from saved answers. Do the same on the page.
function withdraw(documentId, why) {
  for (const article of $("thread").querySelectorAll(`article[data-documents~="${CSS.escape(documentId)}"]`)) drawRemoved(article, why);
}

function drawResults(article, r, question, wantSteps) {
  const found = r.results, warnings = r.warnings || [];
  const headline = found.length ? `${plural(found.length, "passage")} found, best first` : "No matching passages. Try other words, or widen the file type and document.";
  article.append(el("p", { className: "muted", textContent: headline }), ...warnings.map((w) => el("p", { className: "note", textContent: w })),
    ...found.map((s) => sourceBox(s, { preview: true })));
  if (wantSteps) article.append(steps(r, question));
  if (article.isConnected) announce([headline, ...warnings].join(". "));
}

async function ask(question, { chosen = choices(), fresh = false } = {}) {
  if (thread.busy) return;
  const asking = fresh || mode() === "ask", here = thread, article = turn(question), wantSteps = $("debug").checked;
  const waiting = el("p", { className: "muted", textContent: asking ? "Searching your documents and writing an answer…" : "Searching your documents…" });
  article.append(waiting);
  $("thread").append(article);
  drawEmpty();
  article.scrollIntoView({ block: "start" });
  announce(waiting.textContent);
  setBusy(here, true);
  const body = { question, debug: wantSteps, ...chosen, ...(asking && { format: "both", conversation_id: here.id || "new", use_cache: !fresh }) };
  try {
    const r = await (await api(asking ? "/ask" : "/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
    waiting.remove();
    if (!asking) return drawResults(article, r, question, wantSteps);
    drawAnswer(article, r, question, chosen);
    here.id = r.conversation_id;
    if (here === thread) remember(here.id);
    else if (here.id && here.id === thread.id) $("thread").append(article); // it was left and opened again meanwhile
    const text = r.human.plain_text;
    if (here === thread) announce(text.length > 600 ? "The answer is ready, below the question." : `Answer: ${text}`);
    loadConversations();
  } catch (e) {
    waiting.remove();
    if (asking && e.status === 404) { // deleted in another tab, or expired
      here.id = null;
      if (here === thread) remember(null);
      e.message = "This conversation no longer exists. Send the question again to start a new one.";
      loadConversations();
    }
    alertIn(article, e);
    if (here === thread && !$("question").value) $("question").value = question;
  } finally { setBusy(here, false); }
}

// ---------- saved conversations ----------
function tellSaved(text, failed = false) {
  $("saved-note").textContent = text;
  $("saved-note").className = failed ? "error" : "muted";
  announce(text);
}

async function loadConversations() {
  try { conversations = await (await api("/conversations")).json(); } catch (e) { return tellSaved(e.message, true); }
  drawConversations();
}

function drawConversations() {
  $("delete-all").hidden = !conversations.length;
  $("saved-empty").hidden = conversations.length > 0;
  if ($("talks").querySelector("form")) return; // a name is being typed; closing that form draws the list
  const active = document.activeElement, at = active.closest?.("#talks li")?.dataset.id, action = active.dataset.action;
  $("talks").replaceChildren(...conversations.map(conversationRow));
  if (at) focusRow(at, action);
}

const focusRow = (id, action) => $("talks").querySelector(`li[data-id="${CSS.escape(id)}"] [data-action="${action}"]`)?.focus();

function conversationRow(c) {
  const act = (label, run, props = {}) => {
    const b = el("button", { type: "button", textContent: label, ariaLabel: `${label} ${c.title}`, ...props,
      onclick: () => run().catch((e) => tellSaved(e.message, true)) });
    b.dataset.action = label;
    return b;
  };
  const open = act("Open", () => openConversation(c.id), { textContent: c.title, ariaLabel: null, className: "title" });
  if (c.id === thread.id) open.setAttribute("aria-current", "true");
  const node = el("li", {}, open, el("div", { className: "row" },
    el("span", { className: "small", textContent: `${plural(c.turns, "question")}, ${new Date(c.updated * 1000).toLocaleDateString(undefined, { dateStyle: "medium" })}` }),
    act("Rename", async () => renameForm(node, c)), act("Delete", () => deleteConversation(c), { className: "danger" })));
  node.dataset.id = c.id;
  return node;
}

function renameForm(node, c) {
  const close = () => { form.remove(); drawConversations(); focusRow(c.id, "Rename"); };
  const name = el("input", { value: c.title, maxLength: 120, required: true });
  const form = el("form", {}, el("label", {}, "Name", name),
    el("div", { className: "row" }, el("button", { textContent: "Save" }), el("button", { type: "button", textContent: "Cancel", onclick: close })));
  form.onkeydown = (e) => { if (e.key === "Escape") close(); };
  form.onsubmit = async (e) => {
    e.preventDefault();
    form.querySelector(".error")?.remove();
    try {
      await api(`/conversations/${c.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title: name.value }) });
      await loadConversations();
      close();
      tellSaved("Renamed.");
    } catch (err) { alertIn(form, err); }
  };
  $("talks").querySelector("form")?.querySelector("[type=button]").click(); // one at a time
  ($("talks").querySelector(`li[data-id="${CSS.escape(c.id)}"]`) || node).replaceChildren(form);
  name.select();
}

async function openConversation(id, byUser = true) {
  reset(id);
  const here = thread;
  setBusy(here, true);
  drawEmpty();
  if (byUser) show("ask");
  try {
    const found = await (await api(`/conversations/${id}?format=both`)).json();
    if (here !== thread) return;
    remember(id);
    for (const t of found.turns) {
      const article = turn(t.question);
      if (t.human) drawAnswer(article, t, t.question);
      else drawRemoved(article, t.removed);
      $("thread").append(article);
    }
    const last = $("thread").lastElementChild;
    last?.scrollIntoView({ block: "start" });
    if (byUser) last?.querySelector("h2").focus({ preventScroll: true });
    announce(`Opened ${found.title}, ${plural(found.turns.length, "question")}`);
  } catch (e) {
    if (here !== thread) return;
    reset();
    remember(null);
    $("empty").textContent = "";
    $("thread").append(el("p", { className: "error", textContent: e.status === 404 ? "This conversation no longer exists." : e.message, role: "alert" }));
  } finally {
    setBusy(here, false);
    if (here === thread) drawEmpty();
    await loadConversations();
  }
}

function newConversation() {
  reset();
  remember(null);
  drawConversations();
  show("ask");
  $("question").focus();
  announce("New conversation");
}

function forget() {
  reset();
  remember(null);
}

async function deleteConversation(c) {
  if (!await confirmed(`Delete "${c.title}"? Its questions and answers cannot be brought back.`)) return;
  await api(`/conversations/${c.id}`, { method: "DELETE" });
  if (c.id === thread.id) forget();
  await loadConversations();
  tellSaved("Deleted the conversation.");
  $("saved-note").focus(); // the button that had focus is gone
}

async function deleteAll() {
  if (!await confirmed(`Delete all your conversations (${conversations.length})? Their questions and answers cannot be brought back. Your documents stay.`, "Delete all", "Keep them")) return;
  try {
    await api("/conversations", { method: "DELETE" });
    forget();
    await loadConversations();
    tellSaved("Deleted all conversations.");
    $("saved-note").focus();
  } catch (e) { tellSaved(e.message, true); }
}
