"use strict";
// How answers, passages and steps are drawn. Loaded before app.js, which has el(), api() and the shared helpers.

// ---------- passages ----------
const SCORES = { vector: "vector", keyword: "keyword", fused: "combined", rerank: "reranking" };
const scoreText = (scores) => Object.entries(scores || {}).map(([k, v]) => `${SCORES[k] || k} ${v}`).join(", ");
const pages = (s) => (s.page_start == null ? "" : s.page_end == null || s.page_end === s.page_start ? String(s.page_start) : `${s.page_start} to ${s.page_end}`);

const parentPages = (s) => pages({ page_start: s.parent_page_start, page_end: s.parent_page_end });
const onPages = (p) => (p ? `, ${p.includes(" to ") ? "pages" : "page"} ${p}` : "");

const passageParts = (s, forAnswer = false) => [
  s.parent_text && el("p", { className: "small", textContent: `Matched passage${onPages(pages(s))}` }),
  el("p", { className: "passage", dir: "auto", textContent: s.text }),
  s.parent_text && s.parent_text !== s.text && el("details", {},
    el("summary", { textContent: `${forAnswer ? "Show all the text the model read" : "Show the surrounding text"}${onPages(parentPages(s))}` }),
    el("p", { className: "passage", dir: "auto", textContent: s.parent_text })),
  facts([["Document", s.filename], ["Page", pages(s)], ["Section", s.section],
    ["Dated", s.dated], ["Position", s.start == null ? "" : `characters ${s.start} to ${s.end}`], ["Scores", forAnswer ? "" : scoreText(s.scores)]])];

function actions(box, { filename, document_id, page }) {
  const act = (label, run) => el("button", { type: "button", textContent: label, onclick: () => {
    box.querySelector(":scope > .error")?.remove();
    run().catch((e) => alertIn(box, e));
  } });
  const type = extension(filename);
  return el("div", { className: "row" },
    VIEWABLE.includes(type) && act(page != null && type === "pdf" ? `Open at page ${page}` : "Open", () => openFile(document_id, page)),
    act("Download", () => download(document_id, filename)));
}

function sourceBox(s, { title = s.location, preview = false, forAnswer = false } = {}) {
  const box = el("details", {},
    el("summary", {}, `${s.number}. ${title}`, preview && el("span", { className: "preview", dir: "auto", textContent: s.text })),
    ...passageParts(s, forAnswer));
  box.append(actions(box, { ...s, page: s.page_start }));
  box.dataset.source = s.number;
  return box;
}

const alertIn = (node, e) => node.append(el("p", { className: "error", textContent: e.message, role: "alert" }));
const placeName = (p) => [p.filename, p.where].filter(Boolean).join(", ");

// Opens the passage under the text that cites it, and closes it when the same marker is used again.
function togglePassage(marker, place) {
  const text = marker.closest(".cited"), open = text.nextElementSibling;
  const again = marker.ariaExpanded === "true";
  if (open?.classList.contains("quote")) open.remove();
  for (const b of text.querySelectorAll(".cite")) b.ariaExpanded = "false";
  if (again) return;
  marker.ariaExpanded = "true";
  const box = el("div", { className: "quote", role: "group", ariaLabel: `Passage of source ${place.number}` },
    el("p", { className: "small", textContent: `${place.number}. ${placeName(place)}${place.dated ? `, dated ${place.dated}` : ""}` }),
    el("p", { className: "passage", tabIndex: 0, dir: "auto", textContent: place.quote }));
  const row = actions(box, place);
  row.append(el("button", { type: "button", textContent: "Close", onclick: () => { togglePassage(marker, place); marker.focus(); } }));
  box.append(row);
  text.after(box);
  announce(`The passage is open below the text. ${placeName(place)}`);
}

// ---------- answers for people ----------
function marker(place) {
  const b = el("button", { type: "button", className: "cite", textContent: place.number, ariaExpanded: "false",
    ariaLabel: `Show source ${place.number}, ${placeName(place)}`, onclick: () => togglePassage(b, place) });
  return b;
}

const inline = (content, places) => content.map((x) => {
  if (x.cite != null) return places.has(x.cite) ? marker(places.get(x.cite)) : `[${x.cite}]`;
  return x.bold ? el("strong", { textContent: x.text }) : x.text;
});

// Steps keep the number the answer gave them. A bullet inside steps has none.
function listBlock(b, places) {
  const top = el(b.type === "steps" ? "ol" : "ul", { dir: "auto" }), open = [top];
  for (const { level, number, content } of b.items) {
    const tag = number == null ? "UL" : "OL";
    open.length = Math.min(open.length, level + 1);
    if (open.length > 1 && open.length === level + 1 && open.at(-1).tagName !== tag) open.pop(); // the kind of list changes
    if (level >= open.length && open.at(-1).lastElementChild) {
      const inner = el(tag);
      open.at(-1).lastElementChild.append(inner);
      open.push(inner);
    }
    const into = open.at(-1), numbered = into.tagName === "OL";
    into.append(el("li", { ...(numbered && number != null && { value: number }), className: numbered && number == null ? "bullet" : "" },
      el("span", { className: "cited" }, ...inline(content, places))));
  }
  return top;
}

function tableBlock(b, places) {
  const columns = Math.max(b.header.length, ...b.rows.map((r) => r.length));
  const line = (cells, tag, props) => el("tr", {}, ...Array.from({ length: columns }, (_, i) =>
    el(cells[i]?.length ? tag : "td", cells[i]?.length ? props : {}, ...inline(cells[i] || [], places))));
  // It can be focused, so that the arrow keys can scroll it.
  return el("div", { className: "scroller cited", tabIndex: 0, role: "region", ariaLabel: "Table" },
    el("table", { dir: "auto" }, el("thead", {}, line(b.header, "th", { scope: "col" })), el("tbody", {}, ...b.rows.map((r) => line(r, "td", {})))));
}

function block(b, places) {
  if (b.type === "table") return tableBlock(b, places);
  if (b.type === "bullets" || b.type === "steps") return listBlock(b, places);
  return el(b.type === "heading" ? "h3" : "p", { className: "cited", dir: "auto" }, ...inline(b.content, places));
}

function disagreement(d) {
  const places = new Map(d.places.map((p) => [p.number, p]));
  return el("li", {}, d.statements.length > 0 && el("ul", { dir: "auto" }, ...d.statements.map((s) =>
    el("li", {}, el("span", { className: "cited" }, `${s.text} `, ...inline(s.source_numbers.map((cite) => ({ cite })), places))))),
    d.places.length > 0 && el("p", { className: "cited" }, "Compare ", ...d.places.flatMap((p, i) => [i ? "; " : "", marker(p), ` ${placeName(p)}`])));
}

/** Everything in an answer, in reading order. Empty parts are left out. */
function answerParts({ human: h, machine: m }, question, askAgain) {
  const places = new Map([...h.sources, ...h.also_read].map((p) => [p.number, p]));
  const passages = new Map(m.sources.map((s) => [s.number, s]));
  const note = (text) => el("p", { className: "note", dir: "auto", textContent: text });
  const part = (title, lines, className = "") => (lines.length ? [el("h3", { className: "part", textContent: title }), el("ul", { className, dir: "auto" }, ...lines)] : []);
  const words = (list) => list.map((textContent) => el("li", { textContent }));
  const boxes = (list) => list.map((p) => sourceBox(passages.get(p.number), { title: placeName(p), forAnswer: true }));
  return [
    h.notice && note(h.notice),
    h.understood_as && el("p", { className: "small", dir: "auto" }, "Understood as: ", el("bdi", { textContent: h.understood_as })),
    h.assumption && el("p", { className: "small", dir: "auto", textContent: h.assumption }),
    el("div", { className: "answer" }, ...h.answer.map((b) => block(b, places))),
    ...h.cautions.map(note),
    ...part("Where the documents disagree", h.disagreements.map(disagreement), "plain"),
    ...part("What the documents do not say", words(h.missing)),
    ...part("What to do next", words(h.next_steps)),
    ...(h.sources.length ? [el("h3", { className: "part", textContent: "Sources" }), ...boxes(h.sources)] : []),
    h.also_read.length > 0 && el("details", { className: "others" },
      el("summary", { textContent: `Other passages read (${h.also_read.length})` }), ...boxes(h.also_read)),
    // A saved answer was not made now, so it has no steps to show.
    m.cached ? el("p", { className: "small", textContent: `${h.about}.` }) : m.finish_reason && steps(m, question, h.about),
    el("div", { className: "row tools" },
      m.cached && el("button", { type: "button", textContent: "Ask again", onclick: askAgain }),
      copyButton("Copy text", () => h.plain_text),
      copyButton("Copy JSON", () => JSON.stringify({ ...m, debug: undefined }, null, 2))),
  ].filter(Boolean);
}

function copyButton(label, text) {
  const b = el("button", { type: "button", textContent: label, onclick: async () => {
    const done = await copy(text());
    b.textContent = done ? "Copied" : "Could not copy";
    announce(done ? "Copied" : "Could not copy. Select the text instead.");
    setTimeout(() => { b.textContent = label; }, 2000);
  } });
  return b;
}

async function copy(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* blocked, or the page is not on https */ }
  const box = el("textarea", { value: text, className: "sr", readOnly: true }), active = document.activeElement;
  document.body.append(box);
  box.select();
  const done = document.execCommand("copy");
  box.remove();
  active?.focus();
  return done;
}

// ---------- steps ----------
const TIMINGS = { understand: "understanding the question", embed_query: "query embedding", vector_search: "vector search", keyword_search: "keyword search" };

// Shows what the response contains. Search has no answer, and any step can be switched off on the server.
function steps(r, question, about) {
  const t = r.timings_ms || {}, d = r.debug || {}, found = r.sources || r.results || [];
  const item = (title, ...body) => el("li", {}, el("strong", { textContent: title }), " ", ...body);
  const more = (title, text) => text && el("details", {}, el("summary", { textContent: title }), el("pre", { textContent: text }));
  const known = ["rerank", "generation", "total"];
  const searches = Object.entries(t).filter(([k]) => !known.includes(k)).map(([k, v]) => `${TIMINGS[k] || k.replaceAll("_", " ")} ${v} ms`);
  const usage = r.usage || {};
  return el("details", { open: r.answer == null, className: "how" },
    el("summary", { textContent: (r.answer == null ? "How this was found" : "How this was answered") + (t.total == null ? "" : `, ${t.total} ms`) }),
    about && el("p", { className: "small", textContent: `${about}.` }),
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
