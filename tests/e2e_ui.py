"""Browser check of the whole flow with fake models. Run: python -m tests.e2e_ui [chromium path] [screenshot folder]"""
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from app.api.main import create_app
from app.config import Settings
from tests.conftest import ALICE, FakeEmbedder, FakeLLM

PORT = 8765


def main(chromium=None, shots=None):
    llm = FakeLLM()
    llm.reply = "You get 24 days of annual leave [1]. <img src=x onerror=alert(1)>"
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(Settings(users={ALICE: "alice"}, data_dir=Path(folder)), llm=llm, embedder=FakeEmbedder())
        server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="warning"))
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:
            time.sleep(0.05)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chromium, args=["--no-sandbox", "--headless=new"])
            page = browser.new_page(viewport={"width": 375, "height": 760})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: errors.append("dialog opened"))
            snap = lambda n: shots and page.screenshot(path=f"{shots}/{n}.png")
            page.goto(f"http://127.0.0.1:{PORT}/")
            page.get_by_label("Access key").fill("wrong")
            page.get_by_role("button", name="Continue").click()
            expect(page.get_by_text("not accepted")).to_be_visible()
            page.get_by_label("Access key").fill(ALICE)
            page.get_by_role("button", name="Continue").click()
            expect(page.get_by_text("Add files")).to_be_visible()
            page.locator("#files").set_input_files(Path(__file__).parents[1] / "eval/corpus/handbook.md")
            expect(page.get_by_text("Ready, 6 passages")).to_be_visible(timeout=10000)
            snap("documents")
            page.locator("#tab-ask").click()
            page.get_by_label("Show steps").check()
            page.get_by_label("Question", exact=True).fill("How many days of annual leave?")
            page.locator("#send").click()
            page.get_by_role("button", name="Show source 1").click()
            expect(page.locator("details[open] .passage").first).to_contain_text("24 days")
            expect(page.get_by_text("Citations checked")).to_be_visible()
            assert page.locator("article img").count() == 0, "model output was rendered as HTML"
            snap("answer")
            wide = page.evaluate("document.documentElement.scrollWidth > innerWidth")
            assert not wide, "page scrolls sideways at 375 px"
            page.locator("#tab-docs").click()
            page.get_by_role("button", name="Delete").first.click()
            page.locator("dialog").get_by_role("button", name="Delete").click()
            expect(page.locator("#list li")).to_have_count(0)
            assert not errors, errors
            browser.close()
        server.should_exit = True
    print("browser check passed")


if __name__ == "__main__":
    main(*sys.argv[1:])
