"""Browser check of the whole flow with fake models. Run: python -m tests.e2e_ui [chromium path] [screenshot folder]"""
import io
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
    expect(page.get_by_text("Citations checked")).to_be_visible()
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
    source = page.locator("article").last.locator("details[data-source='1']")
    expect(source.locator(".passage")).to_contain_text("24 days")
    expect(source.locator("summary")).to_be_focused()
    expect(source.locator("dl")).to_contain_text("Section")
    expect(source.locator("dl")).to_contain_text("handbook.md")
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


def main(chromium=None, shots=None):
    llm, embedder = FakeLLM(), SlowEmbedder()
    llm.reply = "You get 24 days of annual leave [1]. <img src=x onerror=alert(1)>"
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(Settings(users={ALICE: "alice"}, data_dir=Path(folder)), llm=llm, embedder=embedder)
        server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.05)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chromium, args=["--no-sandbox", "--headless=new"])
            page = browser.new_page(viewport={"width": 375, "height": 760})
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
