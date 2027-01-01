"""Browser check of the whole flow with fake models. Run: python -m tests.e2e_ui [chromium path] [screenshot folder]"""
import io
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from reportlab.pdfgen import canvas

from app.api.main import create_app
from app.config import Settings
from app.interfaces import Completion
from tests.conftest import ALICE, FakeEmbedder, FakeLLM

PORT = 8765
CORPUS = Path(__file__).parents[1] / "eval/corpus"


class SlowEmbedder(FakeEmbedder):
    """Waits for the test when indexing, so the processing state can be looked at."""

    def __init__(self):
        super().__init__()
        self.go = threading.Event()
        self.go.set()

    def embed(self, texts, kind):
        if kind == "document":
            self.go.wait(20)
        return super().embed(texts, kind)


HOSTILE = "<img src=x onerror=alert(1)>"
LIST_AND_TABLE = f"""## Leave {HOSTILE}
Full-time staff get **24 days** of annual leave [1].

1. Ask your manager [1]
   - Give the dates [1]
2. Wait for a reply [1]

| Kind | Days | Carry over | Certificate |
|---|---|---|---|
| Annual leave | 24 [1] | Up to 5 days | Not needed |
| Sick leave {HOSTILE} | 12 [2] | None | After 3 days |

MISSING: how to apply for unpaid leave
CONFLICT: [1] [2]"""


STEPS = "1. Write it down [1]\n3. Send it [1]\n   - By post [1]\n   7. Keep the receipt [1]"
ARABIC = "ما هي مدة الإجازة السنوية؟"
SCRIPT = {"Compare annual": LIST_AND_TABLE, "How many days of sick leave": "Employees get 12 days of paid sick leave [1].",
          "numbered steps": STEPS, ARABIC: "مدة الإجازة ثلاثون يوما [1].\n\n- تطلب من المدير [1]"}


class ScriptedLLM(FakeLLM):
    """Completes follow-ups, and answers some questions from a script."""

    def __init__(self):
        super().__init__()
        self.go, self.finish = threading.Event(), threading.Event()
        self.go.set()
        self.finish.set()

    def complete(self, system, user):
        if system.startswith("You complete follow-up questions"):
            return Completion(json.dumps({"topic_changed": False, "standalone": "How many days of sick leave?"}), 10, 10)
        done = super().complete(system, user)
        asked = user[-600:]  # after the sources
        return next((Completion(text, 100, 10) for words, text in SCRIPT.items() if words in asked), done)

    def stream(self, system, user, on_text):
        """The same answer in small pieces. Waits before the second table row, or the first word, for the test when it wants to look at the draft."""
        done = self.complete(system, user)
        pieces = [done.text[i:i + 7] for i in range(0, len(done.text), 7)]
        for n, piece in enumerate(pieces):
            if n == max(done.text.find("| Sick"), 0) // 7:
                self.go.wait(20)
            time.sleep(0.002)
            on_text(piece)
        self.finish.wait(20)
        return done


def pdf() -> bytes:
    out = io.BytesIO()
    c = canvas.Canvas(out)
    for text in ("The warehouse opens at seven in the morning.", "The forklift must be charged every evening."):
        c.drawString(72, 720, text)
        c.showPage()
    c.save()
    return out.getvalue()


def opened_pdf(page, button) -> tuple[str, bytes]:
    """Address and content of the PDF a button opens. The test browser has no PDF viewer, so the new tab saves it."""
    saved = []
    with page.expect_popup() as tab:
        page.once("popup", lambda t: t.on("download", saved.append))
        button.click()
    for _ in range(100):
        if saved:
            break
        page.wait_for_timeout(50)
    assert saved, "the PDF did not open"
    out = saved[0].url, Path(saved[0].path()).read_bytes()
    tab.value.close()
    return out


def upload(page, name, data):
    page.locator("#files").set_input_files({"name": name, "mimeType": "application/octet-stream", "buffer": data})


def item(page, name):
    return page.locator("#list li").filter(has=page.locator("strong", has_text=name))


def check_width(page, where):
    wide = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
    assert not wide, f"{where} scrolls sideways at {page.viewport_size['width']} px"


def sign_in(page):
    page.goto(f"http://127.0.0.1:{PORT}/")
    expect(page.get_by_label("Access key")).to_be_focused()
    page.keyboard.type("wrong")
    page.keyboard.press("Enter")
    expect(page.get_by_text("not accepted")).to_be_visible()
    page.get_by_label("Access key").fill(ALICE)
    page.get_by_role("button", name="Continue").click()
    expect(page.get_by_text("Add files")).to_be_visible()


def add_documents(page, embedder, snap):
    embedder.go.clear()
    page.locator("#files").set_input_files(CORPUS / "handbook.md")
    expect(page.get_by_role("progressbar", name="Processing handbook.md")).to_be_visible()
    # Progress updates must not take the keyboard focus away.
    item(page, "handbook.md").get_by_role("button", name="Download").focus()
    snap("processing")
    embedder.go.set()
    expect(page.get_by_text("Ready, 6 passages")).to_be_visible(timeout=10000)
    expect(page.locator("#announce")).to_have_text("handbook.md is ready.")
    expect(item(page, "handbook.md").get_by_role("button", name="Download")).to_be_focused()
    upload(page, "warehouse.pdf", pdf())
    expect(item(page, "warehouse.pdf")).to_contain_text("Ready, 1 passage", timeout=15000)
    upload(page, "notes.html", b"<h1>Parking</h1><p>Visitors park behind the building.</p><script>alert(1)</script>")
    expect(item(page, "notes.html")).to_contain_text("Ready", timeout=10000)

    details = item(page, "warehouse.pdf")
    details.locator("summary").click()
    for text in ("PDF (.pdf)", "KB", "Added", "Version", "fake/1"):
        expect(details.locator("dl")).to_contain_text(text)
    snap("documents")
    check_width(page, "Documents")


def check_open(page):
    expect(item(page, "notes.html").get_by_role("button", name="Open")).to_have_count(0)
    expect(item(page, "handbook.md").get_by_role("button", name="Open")).to_have_count(0)
    button = item(page, "warehouse.pdf").get_by_role("button", name="Open")
    address, data = opened_pdf(page, button)
    assert address.startswith("blob:") and data.startswith(b"%PDF")
    picture = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(picture, "PNG")
    upload(page, "plan.png", picture.getvalue())
    with page.expect_popup() as tab:
        item(page, "plan.png").get_by_role("button", name="Open").click()
    tab.value.wait_for_url("blob:**")
    assert tab.value.evaluate("document.contentType") == "image/png"
    tab.value.close()
    # Whatever the file is called, a type that could run script is never opened.
    for kind in ("text/html", "image/svg+xml"):
        page.route("**/api/documents/*/file", lambda r, _, k=kind: r.fulfill(content_type=k, body="<svg/>"))
        button.click()
        expect(page.locator("#upload-note")).to_contain_text("cannot be opened here")
        page.unroute("**/api/documents/*/file")
        page.evaluate("document.querySelector('#upload-note').textContent = ''")
    assert len(page.context.pages) == 1, "a refused file left a tab open"


def check_failures(page, llm, snap):
    # The blank picture has no text, so it fails too. Let it finish first, or both may be reported together.
    expect(item(page, "plan.png")).to_contain_text("Failed", timeout=20000)
    upload(page, "tool.exe", b"MZ")
    expect(page.locator("#upload-note")).to_contain_text("tool.exe: '.exe' files are not supported")
    upload(page, "broken.pdf", b"%PDF-1.4 this is not really a PDF")
    expect(item(page, "broken.pdf")).to_contain_text("Failed", timeout=20000)
    expect(item(page, "broken.pdf").locator(".note")).to_be_visible()
    expect(page.locator("#upload-note")).to_have_text("broken.pdf failed.")
    snap("failures")
    page.locator("#tab-ask").click()
    box = page.locator("#question")
    llm.broken = True
    box.fill("Will this fail?")
    page.locator("#send").click()
    expect(page.get_by_role("alert").filter(has_text="The model provider failed")).to_be_visible()
    expect(box).to_have_value("Will this fail?")
    llm.broken = False
    page.route("**/api/ask/stream", lambda r: r.abort())
    page.locator("#send").click()
    expect(page.get_by_role("alert").filter(has_text="could not be reached")).to_be_visible()
    page.unroute("**/api/ask/stream")
    failed = page.locator("#failed article")
    expect(failed).to_have_count(1)  # the same question again replaces its first failure
    box.fill("")
    failed.get_by_role("button", name="Dismiss").click()
    expect(failed).to_have_count(0)
    expect(box).to_be_focused()


def ask_by_keyboard(page, snap):
    """Ask, open a citation and change mode without a pointer."""
    page.locator("#tab-ask").focus()
    page.keyboard.press("Enter")
    for _ in range(6):
        if page.evaluate("document.activeElement.id") == "debug":
            break
        page.keyboard.press("Tab")
    page.keyboard.press("Space")
    expect(page.get_by_label("Show steps")).to_be_checked()
    page.keyboard.press("Tab")
    expect(page.get_by_label("Question", exact=True)).to_be_focused()
    page.keyboard.type("How many days of annual leave?")
    page.keyboard.press("Enter")
    how = page.locator(".how").last
    expect(how.locator("> summary")).to_be_visible()
    assert not how.evaluate("e => e.open"), "the steps are open before anyone asked for them"
    expect(page.locator("#announce")).to_contain_text("Answer: You get 24 days")
    cite = page.get_by_role("button", name="Show source 1")
    for _ in range(60):
        if cite.evaluate("e => e === document.activeElement"):
            break
        page.keyboard.press("Shift+Tab")
    expect(cite).to_be_focused()
    outline = cite.evaluate("e => getComputedStyle(e).outlineStyle")
    assert outline != "none", "focus is not visible on a citation"
    page.keyboard.press("Enter")
    passage = page.locator("article").last.get_by_role("group", name="Passage of source 1")
    expect(passage).to_contain_text("24 days")
    expect(cite).to_have_attribute("aria-expanded", "true")
    expect(cite).to_be_focused()
    snap("passage")
    page.keyboard.press("Enter")
    expect(passage).to_have_count(0)
    source = page.locator("article").last.locator("[data-source='1']").first
    source.locator("summary").focus()
    page.keyboard.press("Enter")
    expect(source.locator("dl")).to_contain_text("Section")
    expect(source.locator("dl")).to_contain_text("handbook.md")
    how.locator("> summary").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_text("Citations checked")).to_be_visible()
    assert page.locator("article img").count() == 0, "model output was rendered as HTML"
    snap("answer")
    page.locator(".how").last.scroll_into_view_if_needed()
    snap("steps")
    check_width(page, "An answer with steps")


def search(page, llm, snap):
    """Search finds passages without calling the model, and the filters narrow it."""
    calls = len(llm.calls)
    page.get_by_role("radio", name="Ask").focus()
    page.keyboard.press("ArrowRight")
    expect(page.get_by_role("radio", name="Search")).to_be_checked()
    expect(page.locator("#send")).to_have_text("Search")
    page.locator("#question").fill("forklift charged every evening")
    page.locator("#send").click()
    found = page.locator("article").last
    expect(found.get_by_text("found, best first")).to_be_visible()
    expect(found.get_by_text("How this was found")).to_be_visible()
    first = found.locator("[data-source='1']")
    first.locator("summary").click()
    expect(first.locator("dl")).to_contain_text("Page1 to 2")  # two short pages share one passage
    snap("search")
    check_width(page, "Search results")
    address, _ = opened_pdf(page, first.get_by_role("button", name="Open at page 1"))
    assert address.startswith("blob:")

    page.get_by_label("File type").select_option("md")
    expect(page.get_by_role("combobox", name="Document", exact=True).locator("option")).to_have_text(["All documents", "handbook.md"])
    page.locator("#question").fill("forklift charged every evening")
    page.locator("#send").click()
    expect(page.locator("article").last.get_by_text("found, best first")).to_be_visible()
    names = page.locator("article").last.locator("[data-source] > summary").all_inner_texts()
    assert names and all("handbook.md" in n for n in names), names
    assert len(llm.calls) == calls, "search called the model"


def send(page, question):
    page.locator("#question").fill(question)
    page.locator("#send").click()
    answer = page.locator("article").last
    expect(answer.locator("h2")).to_have_text(question)
    expect(answer.get_by_role("button", name="Copy text")).to_be_visible()
    return answer


def check_targets(page, where):
    small = page.evaluate("""[...document.querySelectorAll('button, summary, select')].filter(e => e.checkVisibility())
        .map(e => [e.textContent, e.getBoundingClientRect()]).filter(([, r]) => r.width < 24 || r.height < 24).map(([t]) => t)""")
    assert not small, f"{where} has targets under 24 px: {small}"


def check_headings(page):
    levels = page.evaluate("[...document.querySelectorAll('h1,h2,h3,h4')].filter(e => e.checkVisibility()).map(e => +e.tagName[1])")
    assert levels[0] == 1 and all(b <= a + 1 for a, b in zip(levels, levels[1:])), levels


def new_conversation(page):
    page.get_by_role("button", name="New conversation").click()
    expect(page.locator("article")).to_have_count(0)
    expect(page.locator("#question")).to_be_focused()


def conversations(page, llm, snap):
    """Follow-ups, saved answers, reopening after a reload, and renaming. Runs on a phone-sized screen."""
    page.get_by_role("radio", name="Ask").check()
    page.get_by_label("Show steps").uncheck()
    page.get_by_label("File type").select_option("")
    new_conversation(page)
    first = send(page, f"How many days of annual leave? {HOSTILE}")
    expect(first.get_by_role("button", name="Ask again")).to_have_count(0)

    # A follow-up in the same conversation keeps the document choice.
    page.get_by_role("combobox", name="Document", exact=True).select_option(label="handbook.md")
    with page.expect_request("**/api/ask/stream") as sent:
        second = send(page, "And sick leave?")
    body = sent.value.post_data_json
    assert body["conversation_id"] not in (None, "new") and len(body["document_ids"]) == 1, body
    expect(second.get_by_text("Understood as: How many days of sick leave")).to_be_visible()
    expect(page.locator("article")).to_have_count(2)
    snap("follow-up")
    page.get_by_role("combobox", name="Document", exact=True).select_option("")

    # A list, a table, a part that is missing and a disagreement.
    new_conversation(page)
    answer = send(page, "Compare annual and sick leave")
    expect(answer.locator(".answer ol > li")).to_have_count(2)
    expect(answer.locator(".answer ol ul > li")).to_have_count(1)
    expect(answer.locator("thead th[scope=col]")).to_have_text(["Kind", "Days", "Carry over", "Certificate"])
    expect(answer.locator("tbody tr")).to_have_count(2)
    expect(answer.locator("h3")).to_have_text([f"Leave {HOSTILE}", "Where the documents disagree", "What the documents do not say", "You could ask", "Sources"])
    box = answer.locator(".scroller")
    assert box.evaluate("e => e.scrollWidth > e.clientWidth"), "the table should scroll in its own box"
    answer.locator("td .cite").first.click()
    expect(answer.locator(".scroller + .quote")).to_contain_text("24 days")
    check_width(page, "A table")
    check_targets(page, "An answer")
    check_headings(page)
    snap("list")
    box.scroll_into_view_if_needed()
    snap("table")
    answer.locator("h3", has_text="disagree").scroll_into_view_if_needed()
    page.mouse.wheel(0, 500)
    page.wait_for_timeout(200)
    snap("after-table")

    answer.get_by_role("button", name="Copy text").click()
    expect(page.locator("#announce")).to_have_text("Copied")
    assert "Sources:" in page.evaluate("navigator.clipboard.readText()")
    answer.get_by_role("button", name="Copy JSON").click()
    page.wait_for_function("navigator.clipboard.readText().then(t => t.startsWith('{'))")
    copied = json.loads(page.evaluate("navigator.clipboard.readText()"))
    assert copied["citations"] == [1, 2] and "debug" not in copied

    # The same first question again comes from the saved answers, until a new answer is asked for.
    new_conversation(page)
    send(page, "How many days of sick leave?")
    new_conversation(page)
    calls = len(llm.calls)
    cached = send(page, "How many days of sick leave?")
    expect(cached.get_by_text("earlier identical question")).to_be_visible()
    assert len(llm.calls) == calls, "the model was called for a saved answer"
    snap("cached")
    with page.expect_request("**/api/ask/stream") as sent:
        cached.get_by_role("button", name="Ask again").click()
    assert sent.value.post_data_json["use_cache"] is False
    expect(page.locator("article")).to_have_count(2)
    expect(page.locator("article").last.get_by_role("button", name="Copy text")).to_be_visible()
    expect(page.locator("article").last.get_by_text("earlier identical question")).to_have_count(0)

    # The open conversation is still there after a reload.
    page.reload()
    expect(page.locator("article")).to_have_count(2)
    page.locator("#tab-saved").click()
    expect(page.locator("#ask")).to_be_hidden()
    rows = page.locator("#talks li")
    expect(rows.first).to_contain_text("How many days of sick leave?")
    expect(rows.first.locator("[aria-current]")).to_have_count(1)
    check_width(page, "Conversations")
    check_targets(page, "Conversations")
    snap("conversations")

    # Open, rename and delete with the keyboard.
    old = rows.filter(has_text=HOSTILE).first
    old.locator(".title").focus()
    page.keyboard.press("Enter")
    expect(page.locator("article")).to_have_count(2)
    expect(page.locator("article h2").last).to_be_focused()
    expect(page.locator("article").last).to_contain_text("Understood as")
    send(page, "And sick leave?")
    expect(page.locator("article")).to_have_count(3)
    page.locator("#tab-saved").click()
    expect(rows.first).to_contain_text(HOSTILE)  # the latest activity comes first
    rows.first.get_by_role("button", name="Rename").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Escape")
    expect(rows.first.get_by_role("button", name="Rename")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_label("Name", exact=True)).to_be_focused()
    page.keyboard.type(f"Leave {HOSTILE}")
    snap("rename")
    page.keyboard.press("Enter")
    expect(rows.first.locator(".title")).to_have_text(f"Leave {HOSTILE}")
    expect(rows.first.get_by_role("button", name="Rename")).to_be_focused()
    count = rows.count()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(page.locator("#confirm-text")).to_contain_text(f"Leave {HOSTILE}")
    page.keyboard.press("Escape")
    expect(rows).to_have_count(count)
    rows.first.get_by_role("button", name="Delete").click()
    page.locator("dialog").get_by_role("button", name="Delete").click()
    expect(rows).to_have_count(count - 1)
    expect(page.locator("#saved-note")).to_be_focused()
    page.locator("#tab-ask").click()
    expect(page.locator("article")).to_have_count(0)  # the open one was deleted
    assert page.locator("article img, #talks img, dialog img").count() == 0, "text was rendered as HTML"

    # An answer that arrives after another conversation was started stays in its own.
    held = []
    page.route("**/api/ask/stream", held.append)
    page.locator("#question").fill("What is the notice period?")
    page.locator("#send").click()
    page.get_by_role("button", name="New conversation").click()
    expect(page.locator("#announce")).to_have_text("New conversation")
    with page.expect_response("**/api/conversations"):
        held[0].continue_()
    expect(page.locator("article")).to_have_count(0)
    expect(page.locator("#announce")).to_have_text("New conversation")
    page.unroute("**/api/ask/stream")
    page.locator("#tab-saved").click()
    expect(rows.first).to_contain_text("What is the notice period?")
    rows.filter(has_text="Compare annual").locator(".title").click()
    expect(page.locator("article table")).to_have_count(1)


def no_raw_marks(page, draft):
    text = draft.inner_text()
    assert not any(mark in text for mark in ("**", "##", "|", "MISSING", "CONFLICT")), text
    assert draft.locator(".cite").count() == 0, "a citation that is not checked yet is a button"


def drafts(page, llm, snap):
    """The draft grows without moving the page or being read out, and the answer takes its place without a jump."""
    page.set_viewport_size({"width": 390, "height": 760})
    page.evaluate("""() => { window.said = []; new MutationObserver(() => said.push(document.querySelector('#announce').textContent))
        .observe(document.querySelector('#announce'), { childList: true }); }""")
    new_conversation(page)
    llm.go.clear()
    llm.finish.clear()
    page.locator("#question").fill("Compare annual and sick leave, as a draft")
    page.locator("#send").click()
    article = page.locator("#thread article").last
    draft = article.locator(".draft")
    expect(draft).to_contain_text("Draft, sources are checked at the end")
    expect(draft.locator("tbody tr")).to_have_count(1)
    expect(draft.locator("strong").first).to_have_text("24 days")
    no_raw_marks(page, draft)
    check_width(page, "A draft")
    assert article.locator("h2").evaluate("e => e.getBoundingClientRect().top") < 100, "the question is not at the top"
    assert page.locator("article img").count() == 0, "a draft was rendered as HTML"
    for scheme in ("dark", "light"):
        page.emulate_media(color_scheme=scheme)
        snap(f"draft-{scheme}")
    page.mouse.move(190, 200)
    page.mouse.wheel(0, 150)
    page.wait_for_timeout(200)
    place = page.evaluate("scrollY")
    assert place > 0
    llm.go.set()
    expect(draft.locator("tbody tr")).to_have_count(2)
    page.wait_for_timeout(200)
    assert page.evaluate("scrollY") == place, "the page scrolled while text arrived"
    no_raw_marks(page, draft)
    line = "() => [...document.querySelectorAll('#thread .answer li')].at(-1).getBoundingClientRect().top"
    before = page.evaluate(line)
    llm.finish.set()
    expect(article.get_by_role("button", name="Copy text")).to_be_visible()
    expect(draft).to_have_count(0)
    page.wait_for_timeout(200)
    after = page.evaluate(line)
    assert abs(after - before) < 12, f"the line being read moved from {before} to {after}"
    said = [t for t in page.evaluate("said") if t]
    said = said[said.index("New conversation") + 1:]
    assert len(said) == 2 and said[0] == "Searching your documents…" and "answer" in said[1].lower(), said
    for scheme in ("dark", "light"):
        page.emulate_media(color_scheme=scheme)
        snap(f"draft-done-{scheme}")

    # A document deleted while the draft is shown takes the draft with it.
    add_text(page, "kestrel.md", "# Kestrel\nThe Kestrel project ends in May.")
    page.locator("#tab-ask").click()
    llm.reply, kept = "The Kestrel project ends in May, **as planned** and as the board agreed [1].", llm.reply
    llm.finish.clear()
    page.locator("#question").fill("When does the Kestrel project end, and who agreed?")
    page.locator("#send").click()
    expect(draft).to_contain_text("ends in May")
    delete_document(page, "kestrel.md")
    page.locator("#tab-ask").click()
    expect(draft).to_have_text("Writing the answer…")
    llm.finish.set()
    expect(article).to_contain_text("a document it used was deleted")
    llm.reply = kept


def suggestions(page, llm, snap):
    """Questions to ask next. One tap asks in the same conversation, but not while an answer is written."""
    long = "What does the handbook say about carrying over annual leave that was not taken before the end of the year?"

    def offer(route):
        text = route.fetch().text()
        head, data = text[:text.rindex("data: ")], json.loads(text[text.rindex("data: ") + 6:])
        data["human"]["try_asking"] = data["machine"]["suggestions"] = [long, f"Who approves leave? {HOSTILE}"]
        route.fulfill(content_type="text/event-stream", body=f"{head}data: {json.dumps(data)}\n\n")
    new_conversation(page)
    page.route("**/api/ask/stream", offer)
    answer = send(page, "How many days of annual leave, please?")
    page.unroute("**/api/ask/stream")
    expect(answer.locator(".next h3")).to_have_text("You could ask")
    buttons = answer.locator(".next button")
    expect(buttons).to_have_text([long, f"Who approves leave? {HOSTILE}"])
    assert answer.evaluate("e => !!(e.querySelector('.next').compareDocumentPosition(e.querySelector('[data-source]')) & 4)")
    check_width(page, "Suggestions")
    check_targets(page, "Suggestions")
    check_headings(page)
    buttons.first.scroll_into_view_if_needed()
    for scheme in ("dark", "light"):
        page.emulate_media(color_scheme=scheme)
        snap(f"suggestions-{scheme}")
    mine = page.evaluate("sessionStorage.getItem('conversation')")
    llm.finish.clear()
    with page.expect_request("**/api/ask/stream") as sent:
        buttons.first.focus()
        page.keyboard.press("Enter")
    assert sent.value.post_data_json["question"] == long and sent.value.post_data_json["conversation_id"] == mine
    expect(page.locator("article")).to_have_count(2)
    expect(page.locator("article h2").last).to_be_focused()
    expect(buttons.first).to_be_hidden()  # only the newest answer offers them
    page.evaluate("askNext('Too early?')")
    expect(page.locator("#announce")).to_have_text("Wait for the current answer first.")
    expect(page.locator("article")).to_have_count(2)
    llm.finish.set()
    expect(page.locator("article").last.get_by_role("button", name="Copy text")).to_be_visible()


def broken_streams(page):
    """Events split anywhere, a stream that stops, errors inside it, and a server without it."""
    got = page.evaluate("""async () => {
        const bytes = new TextEncoder().encode(': hi\\n\\nevent: text\\ndata: {"text":"é ✓ 😀"}\\n\\nevent: text\\r\\ndata: {"text":"b"}\\r\\n\\r\\nevent: done\\ndata: {}');
        const out = [];
        for (const size of [1, 2, 3, 5, 1000]) {
            const body = new ReadableStream({ start(c) { for (let i = 0; i < bytes.length; i += size) c.enqueue(bytes.slice(i, i + size)); c.close(); } });
            const found = [];
            for await (const e of events(body)) found.push(e.name + ':' + e.data.text);
            out.push(found.join());
        }
        return out; }""")
    assert got == ["text:é ✓ 😀,text:b"] * 5, got
    # Whatever the draft stops at, no marker is shown.
    shown = page.evaluate("""text => Array.from({ length: text.length + 1 }, (_, i) =>
        el('div', {}, ...draftBlocks(text.slice(0, i)).map((b) => block(b, new Map()))).textContent)""", LIST_AND_TABLE[:LIST_AND_TABLE.index("MISSING")])
    bad = [t for t in shown if any(mark in t for mark in ("*", "#", "|", "--"))]
    assert not bad, bad[:3]

    new_conversation(page)
    failed, box = page.locator("#failed article"), page.locator("#question")
    piece = 'event: reading\ndata: {"passages": 2}\n\nevent: text\ndata: {"text": "Half an ans"}\n\n'
    problem = json.dumps({"status": 404, "detail": "Conversation not found"})
    for body, message in ((piece, "connection was lost"), (piece + "event: done\ndata: {\n\n", "connection was lost"),
                          (piece + f"event: error\ndata: {problem}\n\n", "no longer exists")):
        page.route("**/api/ask/stream", lambda r, _, b=body: r.fulfill(content_type="text/event-stream", body=b))
        box.fill("How long is the notice period here?")
        page.locator("#send").click()
        expect(failed.get_by_role("alert")).to_contain_text(message)
        expect(failed).to_have_count(1)
        expect(failed).not_to_contain_text("Half an ans")
        page.unroute("**/api/ask/stream")
    failed.get_by_role("button", name="Try again").click()
    expect(page.locator("#thread article").last.get_by_role("button", name="Copy text")).to_be_visible()

    for status, headers in ((404, {"content-type": "text/html"}), (405, {"content-type": "application/problem+json"})):
        page.reload()
        expect(page.locator("#thread article").first).to_be_visible()
        page.route("**/api/ask/stream", lambda r, _, s=status, h=headers: r.fulfill(status=s, headers=h, body="{}"))
        with page.expect_request("**/api/ask"):
            send(page, f"How many days of annual leave? Without streams, {status}")
        page.unroute("**/api/ask/stream")
    page.reload()  # this page has given up on streams
    expect(page.locator("#thread article").first).to_be_visible()


def removed_answers(page, snap):
    """Runs after the handbook was deleted."""
    gone = page.get_by_text("This answer was removed because a document it used was deleted.")
    page.locator("#tab-ask").click()
    expect(gone).to_be_visible()
    page.reload()
    expect(page.locator("article h2")).to_have_text("Compare annual and sick leave")
    expect(gone).to_be_visible()
    expect(page.locator("article table")).to_have_count(0)
    snap("removed")
    page.locator("#tab-saved").click()
    page.get_by_role("button", name="Delete all").click()
    page.locator("dialog").get_by_role("button", name="Delete all").click()
    expect(page.locator("#talks li")).to_have_count(0)
    expect(page.locator("#saved-empty")).to_be_visible()
    snap("no-conversations")


def add_text(page, name, text):
    page.locator("#tab-docs").click()
    upload(page, name, text.encode())
    expect(item(page, name)).to_contain_text("Ready", timeout=10000)


def delete_document(page, name):
    page.locator("#tab-docs").click()
    item(page, name).get_by_role("button", name="Delete").click()
    page.locator("dialog").get_by_role("button", name="Delete").click()
    expect(item(page, name)).to_have_count(0)


def asked_again(page):
    """What the last Ask again button sends."""
    with page.expect_request("**/api/ask/stream") as sent:
        page.locator("article").last.get_by_role("button", name="Ask again").click()
    return sent.value.post_data_json


def failures_after_leaving(page, snap):
    """R19: a question that fails is kept, whatever is open by then."""
    add_text(page, "leave.md", "# Leave\nEmployees receive 12 days of paid sick leave a year.")
    page.locator("#tab-ask").click()
    send(page, "What is the leave policy?")
    mine = page.evaluate("sessionStorage.getItem('conversation')")
    held, failed, box = [], page.locator("#failed article"), page.locator("#question")
    page.route("**/api/ask/stream", held.append)
    box.fill("And sick leave?")
    page.locator("#send").click()
    page.get_by_role("button", name="New conversation").click()
    box.fill("A draft")
    page.wait_for_timeout(100)
    held.pop().abort()
    expect(failed.locator("h2")).to_have_text("And sick leave?")
    expect(failed.get_by_role("alert")).to_contain_text("could not be reached")
    expect(box).to_have_value("A draft")
    check_width(page, "A failed question")
    snap("failed")
    page.get_by_role("button", name="New conversation").click()
    expect(failed).to_have_count(1)

    # It fails again while the documents are shown, and that view says so.
    failed.get_by_role("button", name="Try again").click()
    expect(failed).to_have_count(0)
    page.locator("#tab-docs").click()
    held.pop().abort()
    expect(page.locator("#upload-note")).to_contain_text('"And sick leave?" failed')
    page.unroute("**/api/ask/stream")
    page.locator("#tab-ask").click()
    page.get_by_role("button", name="New conversation").click()
    with page.expect_request("**/api/ask/stream") as sent:
        failed.get_by_role("button", name="Try again").click()
    assert sent.value.post_data_json["conversation_id"] == mine, "the follow-up left its conversation"
    expect(page.locator("#thread article")).to_have_count(2)
    expect(page.locator("#thread article").last).to_contain_text("Understood as")
    expect(box).to_have_value("A draft")
    expect(failed).to_have_count(0)
    box.fill("")


def removed_follow_up(page, snap):
    """R20: asking a removed follow-up again sends the question as the server completed it."""
    def stored():
        return page.evaluate("""async () => (await (await fetch('api/conversations/' + sessionStorage.getItem('conversation'),
            { headers: { Authorization: 'Bearer ' + sessionStorage.getItem('key') } })).json()).turns.map(t => t.standalone)""")
    assert stored()[1] != "And sick leave?", "the follow-up was not completed"
    delete_document(page, "leave.md")
    page.locator("#tab-ask").click()
    expect(page.get_by_text("a document it used was deleted")).to_have_count(2)
    expected = stored()[1]
    assert asked_again(page)["question"] == expected
    expect(page.locator("article")).to_have_count(3)
    expect(page.locator("article").last.locator("h2")).to_have_text(expected)

    # A saved answer that this version cannot read.
    def unreadable(route):
        body = route.fetch().json()
        body["turns"][-1] |= {"human": None, "machine": None, "removed": "unreadable", "standalone": "What is the full question?"}
        route.fulfill(json=body)
    page.route("**/api/conversations/*", unreadable)
    page.reload()
    expect(page.locator("article").last).to_contain_text("This saved answer can no longer be shown.")
    snap("unreadable")
    assert asked_again(page)["question"] == "What is the full question?"
    page.unroute("**/api/conversations/*")


def deleted_while_writing(page):
    """R19: the answer is complete, but its document is deleted before it reaches the page."""
    add_text(page, "secret.md", "# Secret\nThe Kestrel project ends in May.")
    page.locator("#tab-ask").click()
    page.get_by_role("button", name="New conversation").click()
    held = []
    page.route("**/api/ask/stream", lambda r: held.append((r, r.fetch())))
    page.locator("#question").fill("When does the Kestrel project end?")
    page.locator("#send").click()
    delete_document(page, "secret.md")
    page.locator("#tab-ask").click()
    route, response = held.pop()
    assert "project ends in May" in response.text()
    route.fulfill(response=response)
    expect(page.locator("article").last).to_contain_text("a document it used was deleted")
    assert "ends in May" not in page.content(), "the deleted text is on the page"
    page.unroute("**/api/ask/stream")


def steps_and_direction(page, snap):
    """Steps keep their written numbers, and Arabic is laid out from the right (R25)."""
    add_text(page, "ar.md", "مدة الإجازة السنوية ثلاثون يوما. تطلب الإجازة من المدير.")
    page.locator("#tab-ask").click()
    page.get_by_role("button", name="New conversation").click()
    page.get_by_role("combobox", name="Document", exact=True).select_option(label="ar.md")
    answer = send(page, "Show the numbered steps")
    values = "e => [...e.children].map(li => li.value)"
    assert answer.locator(".answer > ol").evaluate(values) == [1, 3]
    expect(answer.locator(".answer > ol > li > ul > li")).to_have_text(["By post 1"])
    assert answer.locator(".answer > ol > li > ol").evaluate(values) == [7]
    snap("written-numbers")

    def rtl(locator):
        assert locator.evaluate("e => getComputedStyle(e).direction") == "rtl", f"{locator} runs left to right"
    page.locator("#question").fill(ARABIC)
    rtl(page.locator("#question"))
    page.get_by_role("button", name="New conversation").click()
    answer = send(page, ARABIC)
    for part in ("h2", ".answer > p", ".answer > ul", ".answer li"):
        rtl(answer.locator(part).first)
    answer.locator(".cite").first.click()
    rtl(answer.locator(".quote .passage"))
    rtl(answer.locator("[data-source='1'] .passage").first)
    check_width(page, "An Arabic answer")
    snap("arabic")
    page.locator("#tab-saved").click()
    rtl(page.locator("#talks .title").first)
    snap("arabic-list")


def main(chromium=None, shots=None):
    llm, embedder = ScriptedLLM(), SlowEmbedder()
    llm.reply = "You get 24 days of annual leave [1]. <img src=x onerror=alert(1)>"
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(Settings(users={ALICE: "alice"}, data_dir=Path(folder), requests_per_minute=1000), llm=llm, embedder=embedder)
        server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.05)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chromium, args=["--no-sandbox", "--headless=new"])
            page = browser.new_page(viewport={"width": 375, "height": 760})
            page.context.grant_permissions(["clipboard-read", "clipboard-write"])
            page.add_init_script("Object.defineProperty(navigator, 'pdfViewerEnabled', { value: true })")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: (errors.append("dialog opened"), d.dismiss()))
            page.on("console", lambda m: "Content Security Policy" in m.text and errors.append(m.text))

            def snap(name):
                if shots:
                    page.screenshot(path=f"{shots}/{name}.png")

            sign_in(page)
            add_documents(page, embedder, snap)
            check_open(page)
            check_failures(page, llm, snap)
            ask_by_keyboard(page, snap)
            search(page, llm, snap)

            page.set_viewport_size({"width": 1280, "height": 800})
            page.emulate_media(color_scheme="dark")
            snap("search-wide-dark")
            check_width(page, "Search results")
            page.set_viewport_size({"width": 375, "height": 760})
            conversations(page, llm, snap)
            drafts(page, llm, snap)
            suggestions(page, llm, snap)
            broken_streams(page)
            page.emulate_media(color_scheme="dark")
            page.locator("#tab-saved").click()
            page.locator("#talks .title", has_text="Compare annual and sick leave").last.click()
            expect(page.locator("article table")).to_have_count(1)
            page.set_viewport_size({"width": 1280, "height": 800})
            expect(page.locator("#saved")).to_be_visible()
            expect(page.locator("#tab-saved")).to_be_hidden()
            check_width(page, "Conversations beside an answer")
            snap("conversations-wide-dark")
            page.emulate_media(color_scheme="light")
            snap("conversations-wide")
            page.emulate_media(color_scheme="dark")
            page.locator("#tab-docs").click()
            snap("documents-wide-dark")
            page.emulate_media(color_scheme="light")
            snap("documents-wide")

            page.set_viewport_size({"width": 375, "height": 760})
            count = page.locator("#list li").count()
            item(page, "handbook.md").get_by_role("button", name="Delete").click()
            snap("delete")
            page.locator("dialog").get_by_role("button", name="Delete").click()
            expect(page.locator("#list li")).to_have_count(count - 1)
            expect(page.locator("#upload-note")).to_be_focused()

            removed_answers(page, snap)
            failures_after_leaving(page, snap)
            removed_follow_up(page, snap)
            deleted_while_writing(page)
            steps_and_direction(page, snap)

            # Without an answer model only search is offered.
            page.get_by_role("button", name="New conversation").first.click()  # or the last one is opened again
            page.route("**/api/config", lambda r: r.fulfill(json=r.fetch().json() | {"llm": None}))
            page.reload()
            expect(page.locator("#empty")).to_contain_text("No answer model is set up")
            expect(page.locator("#modes")).to_be_hidden()
            expect(page.locator("#send")).to_have_text("Search")
            assert not errors, errors
            browser.close()
        server.should_exit = True
        thread.join(10)
    print("browser check passed")


if __name__ == "__main__":
    main(*sys.argv[1:])
