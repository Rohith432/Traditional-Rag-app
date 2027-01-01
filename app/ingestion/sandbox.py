"""Parse an upload in a short-lived, limited process, so a hostile file can only fail itself."""
from __future__ import annotations

import json
import logging
import os
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO

from app.config import Settings
from app.ingestion import parsers
from app.ingestion.parsers import ParseError
from app.interfaces import Block, Parsed

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
MAX_OUTPUT = 100 * 1024 * 1024
MAX_FILE = 512 * 1024 * 1024  # largest file the child may write
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "TESSDATA_PREFIX", "OMP_THREAD_LIMIT", "SYSTEMROOT")
# -I ignores PYTHON* variables and the working directory. Tests replace this constant to simulate hostile parsers;
# no setting, variable or upload can change it.
CHILD = [sys.executable, "-I", "-c",
         f"import sys; sys.path.insert(0, {str(ROOT)!r}); from app.ingestion.sandbox import child; child()"]


def parse(name: str, data: bytes, settings: Settings) -> Parsed:
    ext = Path(name).suffix
    with tempfile.TemporaryDirectory(prefix="rag-parse-", ignore_cleanup_errors=True) as d:
        path = Path(d, "upload" + (ext.lower() if ext.lower() in parsers.SUPPORTED else ""))
        path.write_bytes(data)
        scan(path, settings)
        request = json.dumps({"path": str(path), "ext": ext, "max_pages": settings.max_pages, "ocr": settings.ocr_languages,
                              "timeout": settings.parse_timeout, "memory_mb": settings.parse_memory_mb})
        with tempfile.TemporaryFile(dir=d) as out:
            try:
                code = _run([*CHILD, request], d, settings.parse_timeout, out)
            except subprocess.TimeoutExpired:
                raise ParseError(f"Reading the file took longer than {settings.parse_timeout} seconds") from None
            except OSError as e:
                log.error("the parsing process could not start: %s", type(e).__name__)
                raise ParseError("The file could not be read: the parsing process did not start") from None
            if code:
                log.warning("the parsing process ended with code %s", code)
                raise ParseError("The file could not be read: parsing stopped unexpectedly. It may be damaged or need "
                                 f"more than {settings.parse_memory_mb} MB of memory")
            out.seek(0)
            raw = out.read(MAX_OUTPUT + 1)
    return _result(raw)


def scan(path: Path, settings: Settings) -> None:
    """Raise unless the configured scanner says the file is clean. Without a scanner, do nothing."""
    if not settings.malware_scan_command:
        return
    try:
        command = shlex.split(settings.malware_scan_command)
        if not command:  # otherwise the upload itself would become the command
            raise ValueError("empty command")
        code = _run([*command, str(path.resolve())], str(path.parent), settings.parse_timeout)
    except subprocess.TimeoutExpired:
        raise ParseError("The malware scan took too long, so the file was not read") from None
    except (OSError, ValueError) as e:
        log.error("the malware scanner could not start: %s", type(e).__name__)
        raise ParseError("The malware scanner could not start, so the file was not read") from None
    if code == 1:
        raise ParseError("The malware scanner flagged this file, so it was not read")
    if code:
        log.error("the malware scanner ended with code %s", code)
        raise ParseError(f"The malware scan failed (code {code}), so the file was not read")


def _run(command: list[str], workdir: str, timeout: float, out: BinaryIO | None = None) -> int:
    """Run without a shell or secrets. Nothing in its process group outlives the call."""
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ} | dict.fromkeys(
        ("HOME", "TMPDIR", "TEMP", "TMP"), workdir)
    env.setdefault("LANG", "C.UTF-8")
    process = subprocess.Popen(command, cwd=workdir, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               stdout=out or subprocess.DEVNULL, start_new_session=True)
    try:
        return process.wait(timeout)
    finally:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError):  # already gone; macOS reports the latter for zombies
            pass
        process.wait()


def _result(raw: bytes) -> Parsed:
    """Check every field: a hijacked child could write anything."""
    try:
        if len(raw) > MAX_OUTPUT:
            raise ParseError("The file contains too much text")
        data = json.loads(raw.decode("utf-8", "surrogatepass"))
        if "error" in data:
            raise ParseError(str(data["error"])[:500])
        blocks = [Block(*b) for b in data["blocks"]]
        ok = all(isinstance(t, str) for b in blocks for t in (b.text, b.section, b.header)) and all(
            (b.page is None or type(b.page) is int) and b.kind in ("text", "table", "code") for b in blocks)
        if not ok or not blocks or not all(isinstance(w, str) for w in data["warnings"]):
            raise ValueError
        return Parsed(blocks, list(data["warnings"]))
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ParseError("The file could not be read: parsing gave an invalid result") from None


def child() -> None:
    """Entry point of the parsing process."""
    request = json.loads(sys.argv[1])
    _limit(request["timeout"], request["memory_mb"])
    out = os.fdopen(os.dup(1), "wb")  # keep the result channel clear of anything a library prints
    os.dup2(2, 1)
    try:
        parsed = parsers.parse("upload" + request["ext"], Path(request["path"]).read_bytes(), request["max_pages"],
                               request["ocr"])
        result = {"blocks": [[b.text, b.page, b.section, b.kind, b.header] for b in parsed.blocks],
                  "warnings": parsed.warnings}
    except (ParseError, MemoryError) as e:
        message = str(e)
        if isinstance(e, MemoryError) or isinstance(e.__cause__, MemoryError):
            message = f"The file needs more than {request['memory_mb']} MB of memory to read"
        result = {"error": message}
    raw = json.dumps(result, ensure_ascii=False).encode("utf-8", "surrogatepass")
    with out:
        out.write(raw[:MAX_OUTPUT + 1])


def _limit(timeout: int, memory_mb: int) -> None:
    try:
        import resource
    except ImportError:  # Windows: only the timeout applies
        return
    # RLIMIT_DATA counts memory a process can really use. RLIMIT_AS also counts reserved address space, which made
    # LibreOffice fail at 256 MB here where RLIMIT_DATA worked. Each child process gets the same limit.
    # The CPU limit stops a parser whose server died before it could enforce the timeout.
    for name, value in (("RLIMIT_DATA", memory_mb << 20), ("RLIMIT_CPU", timeout * (os.cpu_count() or 1)),
                        ("RLIMIT_FSIZE", MAX_FILE), ("RLIMIT_CORE", 0)):
        try:
            kind = getattr(resource, name)
            hard = resource.getrlimit(kind)[1]
            value = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(kind, (value, value))
        except (AttributeError, ValueError, OSError):
            pass
    try:  # if the whole machine runs out, Linux ends this process before the server
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:
        pass
