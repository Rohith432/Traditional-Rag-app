import io
import json
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.config import ModelConfig, Settings
from app.ingestion import parsers, sandbox
from app.ingestion.parsers import ParseError

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="memory limits and /proc need Linux")


@pytest.fixture
def hostile(monkeypatch):
    """Replace the parser inside the child. Production has no switch for this: it means patching a constant."""
    def use(body):
        code = (f"import sys; sys.path.insert(0, {str(sandbox.ROOT)!r})\n"
                "import json, os, subprocess, time\n"
                "from app.ingestion import parsers, sandbox\n"
                "from app.interfaces import Block, Parsed\n"
                "def parse(name, data, max_pages, languages):\n"
                + "".join(f"    {line}\n" for line in body.splitlines())
                + "parsers.parse = parse\nsandbox.child()")
        monkeypatch.setattr(sandbox, "CHILD", [sys.executable, "-I", "-c", code])
    return use


def script(tmp_path, body):
    path = tmp_path / "my scanner.py"
    path.write_text(f"import os, sys, time\n{body}")
    return f"'{sys.executable}' -I '{path}' --flag"


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def docx():
    from docx import Document
    d, out = Document(), io.BytesIO()
    d.add_heading("Pay", 1)
    d.add_paragraph("Salary is ₹4,200 – நன்றி 🎉")
    t = d.add_table(2, 2)
    for c, v in zip((c for r in t.rows for c in r.cells), ("Name", "Pay", "Asha", "4200")):
        c.text = v
    d.save(out)
    return out.getvalue()


def xlsx():
    from openpyxl import Workbook
    book, out = Workbook(), io.BytesIO()
    book.active.append(["Item", "Cost"])
    book.active.append(["Tea", 12.5])
    book.save(out)
    return out.getvalue()


def pptx():
    from pptx import Presentation
    p, out = Presentation(), io.BytesIO()
    p.slides.add_slide(p.slide_layouts[5]).shapes.title.text = "Roadmap"
    p.save(out)
    return out.getvalue()


def image(kind):
    from PIL import Image, ImageDraw, ImageFont
    im, out = Image.new("RGB", (900, 200), "white"), io.BytesIO()
    ImageDraw.Draw(im).text((20, 60), "Invoice total 4200 rupees", fill="black", font=ImageFont.load_default(50))
    im.save(out, kind)
    return out.getvalue()


def doc(tmp_path):
    import subprocess
    (tmp_path / "a.txt").write_text("An old format memo")
    subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp_path}/profile", "--headless", "--convert-to", "doc",
                    "--outdir", str(tmp_path), str(tmp_path / "a.txt")], capture_output=True, timeout=90, check=True)
    return (tmp_path / "a.doc").read_bytes()


def outcome(run):
    try:
        return run()
    except ParseError as e:
        return str(e)


@pytest.mark.parametrize("name, data", [
    ("a.md", b"# Pay\ntext\n\n| a | b |\n| 1 | 2 |\n\n```\ncode\n```"), ("a.csv", b"a,b\n1,2"),
    ("a.html", b"<h1>T</h1><p>x</p><table><tr><td>a</td><td>b</td></tr></table>"), ("A.JSON", b'{"a": "\\ud800"}'),
    ("bad.json", b"{oops"), ("latin.txt", b"caf\xe9"), ("a.xml", b"<a><b c='1'>x</b></a>"), ("a.py", b"x = 1\n"),
    ("a.docx", docx), ("a.xlsx", xlsx), ("a.pptx", pptx),
    ("empty.txt", b" "), ("a.exe", b"MZ"), ("none", b"x"), ("odd.\0\ud800'$(x)", b"x"), ("fake.pdf", b"hello"),
    ("broken.pdf", b"%PDF-1.4 junk"), ("bad.docx", b"PK junk"), ("bad.xml", b"<a>")])
def test_result_matches_direct_parsing(name, data):
    data = data() if callable(data) else data
    assert outcome(lambda: sandbox.parse(name, data, Settings())) == outcome(lambda: parsers.parse(name, data))


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Tesseract is not installed")
@pytest.mark.parametrize("kind", ["png", "pdf"])
def test_text_recognition_works_under_the_limits(kind):
    data = image(kind)
    parsed = sandbox.parse(f"a.{kind}", data, Settings())
    assert parsed == parsers.parse(f"a.{kind}", data)
    assert "4200" in parsed.blocks[0].text and parsed.warnings


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_old_word_files_convert_under_the_limits(tmp_path):
    data = doc(tmp_path)
    parsed = sandbox.parse("a.doc", data, Settings())
    assert parsed == parsers.parse("a.doc", data) and "memo" in parsed.blocks[0].text


def test_page_limit_is_passed_on():
    with pytest.raises(ParseError, match="the limit is 0"):
        sandbox.parse("a.pdf", image("pdf"), Settings(max_pages=0))


@linux
def test_hang_is_stopped_with_its_child_processes(hostile, tmp_path):
    pids = tmp_path / "pids"
    hostile(f"p = subprocess.Popen(['sleep', '60'])\nopen({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{p.pid}}')\n"
            "time.sleep(60)")
    start = time.monotonic()
    with pytest.raises(ParseError, match="longer than 2 seconds"):
        sandbox.parse("a.txt", b"x", Settings(parse_timeout=2))
    assert time.monotonic() - start < 10
    found = [int(p) for p in pids.read_text().split()]
    for _ in range(100):
        if not any(map(alive, found)):
            break
        time.sleep(0.02)
    assert len(found) == 2 and not any(map(alive, found))


@linux
def test_child_processes_do_not_outlive_a_successful_parse(hostile, tmp_path):
    pid = tmp_path / "pid"
    hostile(f"open({str(pid)!r}, 'w').write(str(subprocess.Popen(['sleep', '60']).pid))\nreturn Parsed([Block('ok')])")
    assert sandbox.parse("a.txt", b"x", Settings()).blocks[0].text == "ok"
    for _ in range(100):
        if not alive(int(pid.read_text())):
            break
        time.sleep(0.02)
    assert not alive(int(pid.read_text()))


def test_crash_fails_only_its_document(hostile, monkeypatch):
    normal = sandbox.CHILD
    hostile("os.abort()")
    with pytest.raises(ParseError, match="stopped unexpectedly"):
        sandbox.parse("a.txt", b"x", Settings())
    monkeypatch.setattr(sandbox, "CHILD", normal)
    assert sandbox.parse("a.txt", b"still here", Settings()).blocks[0].text == "still here"


@linux
def test_memory_use_is_limited(hostile, tmp_path):
    survived = tmp_path / "survived"
    hostile(f"x = b'x' * (400 << 20)\nopen({str(survived)!r}, 'w').close()\nreturn Parsed([Block('ok')])")
    with pytest.raises(ParseError, match="more than 200 MB of memory"):
        sandbox.parse("a.txt", b"x", Settings(parse_memory_mb=200))
    assert not survived.exists()
    assert sandbox.parse("a.txt", b"x", Settings(parse_memory_mb=1000)).blocks[0].text == "ok"


@pytest.mark.parametrize("body", [
    "raise MemoryError", "try:\n    raise MemoryError\nexcept MemoryError as e:\n    raise parsers.ParseError('x') from e"])
def test_refused_memory_is_named_as_the_cause(hostile, body):
    hostile(body)
    with pytest.raises(ParseError, match="needs more than 2048 MB of memory"):
        sandbox.parse("a.txt", b"x", Settings())


def test_child_sees_no_secrets(hostile, monkeypatch):
    for name in ("OPENAI_API_KEY", "LLM_API_KEY", "RAG_API_KEYS", "AWS_SECRET_ACCESS_KEY", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "secret-value-123")
    hostile("return Parsed([Block(json.dumps([dict(os.environ), sys.argv]))])")
    settings = Settings(llm=ModelConfig("x", "y", "secret-value-123"), users={"secret-value-123": "alice"})
    text = sandbox.parse("a.txt", b"x", settings).blocks[0].text
    assert "secret-value-123" not in text
    assert set(json.loads(text)[0]) <= {*sandbox.KEEP_ENV, "HOME", "TMPDIR", "TEMP", "TMP", "LC_CTYPE"}


def test_printing_does_not_damage_the_result(hostile):
    hostile("print('noise', flush=True)\nos.system('echo noise')\nreturn Parsed([Block('ok')], ['careful'])")
    parsed = sandbox.parse("a.txt", b"x", Settings())
    assert parsed.blocks[0].text == "ok" and parsed.warnings == ["careful"]


def test_output_size_is_limited(monkeypatch):
    monkeypatch.setattr(sandbox, "MAX_OUTPUT", 1000)
    with pytest.raises(ParseError, match="too much text"):
        sandbox.parse("a.txt", b"word " * 1000, Settings())


@pytest.mark.parametrize("raw", [b"", b"[]", b"1", b"\xff", b"[" * 100_000, b'{"blocks": []}',
                                 b'{"blocks": [], "warnings": []}', b'{"blocks": [[1]], "warnings": []}',
                                 b'{"blocks": [["x", "1"]], "warnings": []}', b'{"blocks": [["x"]], "warnings": [1]}',
                                 b'{"blocks": [["x", 1, "", "evil"]], "warnings": []}'])
def test_forged_results_are_refused(raw):
    with pytest.raises(ParseError, match="invalid result"):
        sandbox._result(raw)


def test_two_parses_at_once(hostile, tmp_path):
    # Each child finishes only once it has seen the other one running.
    hostile(f"open(os.path.join({str(tmp_path)!r}, data.decode()), 'w').close()\n"
            f"while len(os.listdir({str(tmp_path)!r})) < 2: time.sleep(0.02)\nreturn Parsed([Block(data.decode())])")
    with ThreadPoolExecutor(2) as pool:
        found = list(pool.map(lambda t: sandbox.parse("a.txt", t, Settings(parse_timeout=30)).blocks[0].text,
                              (b"one", b"two")))
    assert found == ["one", "two"]


def test_clean_scan_lets_the_file_through(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    command = script(tmp_path, "ok = sys.argv[1] == '--flag' and open(sys.argv[2]).read() == 'hi' "
                               "and 'OPENAI_API_KEY' not in os.environ\nsys.exit(0 if ok else 3)")
    assert sandbox.parse("a; exit 1.txt", b"hi", Settings(malware_scan_command=command)).blocks[0].text == "hi"


@pytest.mark.parametrize("body, message", [
    ("sys.exit(1)", "flagged"), ("sys.exit(2)", "scan failed"), ("os.abort()", "scan failed"),
    ("time.sleep(60)", "took too long")])
def test_any_other_scan_result_stops_the_file(tmp_path, monkeypatch, body, message):
    monkeypatch.setattr(sandbox, "CHILD", ["/must-not-start"])
    with pytest.raises(ParseError, match=message):
        limit = 1 if "sleep" in body else 30  # a crash can be slow: some systems save a report first
        sandbox.parse("a.txt", b"hi", Settings(parse_timeout=limit, malware_scan_command=script(tmp_path, body)))


@pytest.mark.parametrize("command", ["/no/such/scanner", "'unclosed", "  "])
def test_broken_scanner_setting_fails_closed(tmp_path, command):
    target = tmp_path / "upload.sh"
    target.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\n")
    target.chmod(0o755)
    with pytest.raises(ParseError, match="could not start"):
        sandbox.scan(target, Settings(malware_scan_command=command))
    assert not os.path.exists(tmp_path / "ran")
