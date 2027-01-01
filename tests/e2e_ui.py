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


class ScriptedLLM(FakeLLM):
    """Completes follow-ups, and writes the long answer when it is asked for a comparison."""

    def complete(self, system, user):
        if system.startswith("You complete follow-up questions"):
            return Completion(json.dumps({"topic_changed": False, "standalone": "How many days of sick leave?"}), 10, 10)
        done = super().complete(system, user)
        if "Compare annual" in user:
            return Completion(LIST_AND_TABLE, 100, 10)
        return Completion("Employees get 12 days of paid sick leave [1].", 100, 10) if "How many days of sick leave" in user else done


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
        page.route("**/api/documents/*/file", lambda r, k=kind: r.fulfill(content_type=k, body="<svg/>"))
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
    page.route("**/api/ask", lambda r: r.abort())
    page.locator("#send").click()
    expect(page.get_by_role("alert").filter(has_text="could not be reached")).to_be_visible()
    page.unroute("**/api/ask")
    box.fill("")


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
    with page.expect_request("**/api/ask") as sent:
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
    expect(answer.locator("h3")).to_have_text([f"Leave {HOSTILE}", "Where the documents disagree", "What the documents do not say", "Sources"])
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
    with page.expect_request("**/api/ask") as sent:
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
    page.route("**/api/ask", held.append)
    page.locator("#question").fill("What is the notice period?")
    page.locator("#send").click()
    page.get_by_role("button", name="New conversation").click()
    expect(page.locator("#announce")).to_have_text("New conversation")
    with page.expect_response("**/api/conversations"):
        held[0].continue_()
    expect(page.locator("article")).to_have_count(0)
    expect(page.locator("#announce")).to_have_text("New conversation")
    page.unroute("**/api/ask")
    page.locator("#tab-saved").click()
    expect(rows.first).to_contain_text("What is the notice period?")
    rows.filter(has_text="Compare annual").locator(".title").click()
    expect(page.locator("article table")).to_have_count(1)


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

            # Without an answer model only search is offered.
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
