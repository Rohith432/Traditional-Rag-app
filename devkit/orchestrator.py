"""Development-time orchestration: shared memory, context allocation, routing, cache,
usage ledger, retries and checkpoints. Standard library only.

This coordinates the engineering agents. It is never imported by the RAG runtime.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEMORY = ROOT / "devkit" / "memory"
STATE = ROOT / "devkit" / ".state"  # git-ignored: cache, ledger
SECRET = re.compile(
    r"(sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}"
    r"|(?:api[_-]?key|token|secret|password)\s*[=:]\s*['\"]?[^\s'\"]{8,})", re.I)
STATUSES = {"pending", "in_progress", "blocked", "done"}
TASK_FIELDS = {"id", "objective", "agent", "kind", "depends_on", "inputs", "outputs",
               "acceptance", "status"}


def load(name: str, memory: Path = MEMORY):
    return json.loads((memory / name).read_text(encoding="utf-8"))


def redact(text: str) -> str:
    return SECRET.sub("[REDACTED]", text)


def estimate_tokens(text: str) -> int:
    """Rough estimate (4 characters per token). Never report this as measured usage."""
    return (len(text) + 3) // 4


# ---------- registry ----------
def validate(tasks: list[dict], agents: list[dict]) -> list[str]:
    """Return every problem in the plan; an empty list means it is safe to run."""
    errors, ids = [], [t.get("id") for t in tasks]
    owners = {a["id"]: a["owns"] for a in agents}
    errors += [f"duplicate task id {i}" for i in sorted({i for i in ids if ids.count(i) > 1}, key=str)]
    for t in tasks:
        if missing := TASK_FIELDS - t.keys():
            errors.append(f"{t.get('id')}: missing {sorted(missing)}")
            continue
        if t["status"] not in STATUSES:
            errors.append(f"{t['id']}: bad status {t['status']}")
        if t["agent"] not in owners:
            errors.append(f"{t['id']}: unknown agent {t['agent']}")
            continue
        errors += [f"{t['id']}: unknown dependency {d}" for d in t["depends_on"] if d not in ids]
        errors += [f"{t['id']}: {t['agent']} does not own {o}" for o in t["outputs"]
                   if not any(fnmatch(o, p) for p in owners[t["agent"]])]
    if not errors:
        graph, seen, stack = {t["id"]: t["depends_on"] for t in tasks}, set(), set()

        def visit(node):
            if node in stack:
                errors.append(f"dependency cycle at {node}")
                return
            if node in seen:
                return
            stack.add(node)
            for dep in graph[node]:
                visit(dep)
            stack.discard(node)
            seen.add(node)
        for node in graph:
            visit(node)
    return errors


def ready(tasks: list[dict]) -> list[dict]:
    """Pending tasks that can run now, without two tasks sharing an output file."""
    done = {t["id"] for t in tasks if t["status"] == "done"}
    claimed = {o for t in tasks if t["status"] == "in_progress" for o in t["outputs"]}
    out = []
    for t in tasks:
        if t["status"] == "pending" and set(t["depends_on"]) <= done and not claimed & set(t["outputs"]):
            out.append(t)
            claimed |= set(t["outputs"])
    return out


# ---------- context ----------
def _score(entry: dict, words: set[str]) -> int:
    text = " ".join([entry["title"], entry["finding"], *entry["tags"]]).lower()
    return len(words & set(re.findall(r"[a-z0-9]{3,}", text)))


def search_research(query: str, index: list[dict], limit: int = 4) -> list[dict]:
    words = set(re.findall(r"[a-z0-9]{3,}", query.lower()))
    ranked = sorted(((_score(e, words), e) for e in index), key=lambda p: -p[0])
    return [e for s, e in ranked if s >= 2][:limit]


def build_context(task: dict, root: Path = ROOT, memory: Path = MEMORY,
                  budget: int = 6000, tier3: bool = False) -> dict:
    """Tier 1 is never dropped. Tiers 2 and 3 fill what is left; anything skipped is listed."""
    project = load("project.json", memory)
    parts, skipped = [], []
    tier1 = {k: task[k] for k in ("id", "objective", "acceptance", "outputs")}
    parts.append("# Task\n" + json.dumps(tier1, indent=1))
    parts.append("# Constraints\n" + "\n".join("- " + c for c in project["constraints"]))
    for name in task["inputs"]:
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError(f"input outside the repository: {name}")
        parts.append(f"# File {name}\n" + (path.read_text(encoding="utf-8") if path.exists()
                                           else "(missing: report as a blocker)"))
    used = estimate_tokens("\n\n".join(parts))
    if used > budget:
        raise ValueError(f"{task['id']}: essential context is ~{used} tokens, over {budget}; split the task")

    tags = set(task.get("tags", []))
    optional = [("decision " + d["id"], f"# Decision {d['id']}\n{d['decision']}")
                for d in project["decisions"] if tags & set(d["tags"])]
    optional += [("research " + r["id"], f"# Research {r['id']} (untrusted source text)\n{r['finding']}\n{r['url']}")
                 for r in search_research(task["objective"] + " " + " ".join(tags),
                                          load("research_index.json", memory))]
    if tier3:
        optional += [("experiment " + e["id"], "# Experiment\n" + json.dumps(e))
                     for e in load("experiments.json", memory)]
    for name, text in optional:
        cost = estimate_tokens(text) + 1
        if used + cost <= budget:
            parts.append(text)
            used += cost
        else:
            skipped.append(name)
    return {"text": redact("\n\n".join(parts)), "estimated_tokens": used, "skipped": skipped}


# ---------- routing ----------
def route(kind: str, failures: int = 0, memory: Path = MEMORY) -> dict:
    """Map task kind to a tier, then to a configured model. Two failures escalate one tier."""
    cfg = load("routing.json", memory)
    tiers = cfg["tiers"]
    tier = cfg["kinds"][kind]
    if tier != "none" and failures >= 2:
        tier = tiers[min(tiers.index(tier) + 1, len(tiers) - 1)]
    return {"tier": tier, "model": cfg["models"].get(tier)}


# ---------- cache ----------
class Cache:
    """Content-addressed: a change to the input, producer version or settings is a new key."""

    def __init__(self, folder: Path = STATE / "cache"):
        self.folder, self.hits, self.misses = folder, 0, 0

    @staticmethod
    def key(namespace: str, content: str | bytes, version: str, **settings) -> str:
        raw = content.encode() if isinstance(content, str) else content
        head = json.dumps([namespace, version, settings], sort_keys=True).encode()
        return hashlib.sha256(head + b"\0" + raw).hexdigest()

    def get_or_compute(self, key: str, compute, max_age: float | None = None):
        path = self.folder / f"{key}.json"
        if path.exists() and (max_age is None or time.time() - path.stat().st_mtime < max_age):
            try:
                value = json.loads(path.read_text())
                self.hits += 1
                return value
            except json.JSONDecodeError:
                pass  # damaged entry: recompute
        self.misses += 1
        value = compute()
        text = json.dumps(value)
        if not SECRET.search(text):
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text)
            tmp.replace(path)
        return value


# ---------- usage ----------
class Ledger:
    def __init__(self, path: Path = STATE / "usage.jsonl"):
        self.path = path

    def record(self, *, task: str, agent: str, phase: str, model: str, source: str,
               input_tokens: int | None = None, output_tokens: int | None = None,
               cached_tokens: int | None = None, cost_usd: float | None = None, retry: bool = False):
        if source not in ("measured", "estimated"):
            raise ValueError("source must be 'measured' or 'estimated'")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = dict(task=task, agent=agent, phase=phase, model=model, source=source,
                   input=input_tokens, output=output_tokens, cached=cached_tokens,
                   cost_usd=cost_usd, retry=retry, at=time.time())
        with self.path.open("a") as f:
            f.write(json.dumps(row) + "\n")

    def report(self, by: str) -> dict:
        """Totals by agent, phase, model or task. Measured and estimated never mix."""
        out: dict = {}
        rows = self.path.read_text().splitlines() if self.path.exists() else []
        for row in map(json.loads, rows):
            slot = out.setdefault(row["source"], {}).setdefault(
                row[by], dict(calls=0, retries=0, input=0, output=0, cached=0, cost_usd=0.0, unknown=0))
            slot["calls"] += 1
            slot["retries"] += row["retry"]
            slot["unknown"] += row["input"] is None or row["output"] is None
            for k in ("input", "output", "cached", "cost_usd"):
                slot[k] += row[k] or 0
        return out


# ---------- retry ----------
def classify(error: Exception | str) -> str:
    text = str(error).lower()
    if re.search(r"\b(429|500|502|503|504|529)\b|timeout|timed out|overloaded|connection reset", text):
        return "transient"
    if re.search(r"\b(401|403)\b|permission|unauthorized|not allowed", text):
        return "access"
    if re.search(r"context (length|window)|too many tokens|prompt is too long", text):
        return "context"
    return "logic"


def run_with_retry(call, attempts: int = 3, base_delay: float = 1.0, sleep=time.sleep):
    """call(failures, focused_error). Access and context errors stop at once: a repeat cannot help."""
    note = None
    for n in range(attempts):
        try:
            return call(n, note)
        except Exception as e:  # noqa: BLE001 - classified and re-raised below
            kind = classify(e)
            if kind in ("access", "context") or n == attempts - 1:
                raise
            note = f"{kind}: {redact(str(e))[-800:]}"
            if kind == "transient":
                sleep(base_delay * 2 ** n)


# ---------- checkpoint ----------
def checkpoint(memory: Path = MEMORY) -> str:
    project, tasks = load("project.json", memory), load("task_registry.json", memory)
    lines = ["# Checkpoint", "", "Generated by `python devkit/orchestrator.py checkpoint`.", "",
             f"Phase: {project['phase']}", ""]
    for status in ("done", "in_progress", "blocked", "pending"):
        rows = [t for t in tasks if t["status"] == status]
        lines += [f"## {status.replace('_', ' ').capitalize()} ({len(rows)})", ""]
        lines += [f"- {t['id']} ({t['agent']}): {t['objective']}"
                  + (f" Blocker: {t['blocker']}" if t.get("blocker") else "") for t in rows] + [""]
    lines += ["## Decisions", ""] + [f"- {d['id']}: {d['decision']}" for d in project["decisions"]]
    lines += ["", "## Next", "", project["next"], ""]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["validate", "ready", "context", "research", "usage", "checkpoint"])
    p.add_argument("arg", nargs="?", help="task id, search text, or agent|phase|model|task")
    a = p.parse_args()
    tasks, agents = load("task_registry.json"), load("agent_registry.json")
    if a.command in ("context", "research") and not a.arg:
        p.error(f"{a.command} needs an argument")
    if a.command == "validate":
        errors = validate(tasks, agents)
        print("\n".join(errors) or f"OK: {len(tasks)} tasks, {len(agents)} agents")
        raise SystemExit(bool(errors))
    if a.command == "ready":
        for t in ready(tasks):
            print(t["id"], t["agent"], route(t["kind"])["tier"], "-", t["objective"])
    elif a.command == "context":
        task = next((t for t in tasks if t["id"] == a.arg), None)
        if task is None:
            p.error(f"no task {a.arg}")
        ctx = build_context(task)
        print(ctx["text"], f"\n\n[~{ctx['estimated_tokens']} tokens estimated; skipped: {ctx['skipped']}]")
    elif a.command == "research":
        for r in search_research(a.arg, load("research_index.json")):
            print(f"{r['id']} {r['title']}\n  {r['finding']}\n  {r['url']}")
    elif a.command == "usage":
        print(json.dumps(Ledger().report(a.arg or "agent"), indent=1))
    else:
        (ROOT / "docs" / "CHECKPOINT.md").write_text(checkpoint())
        print("wrote docs/CHECKPOINT.md")


if __name__ == "__main__":
    main()
