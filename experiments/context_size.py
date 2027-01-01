"""Compare how much context each strategy would send per open task (estimated, 4 chars/token)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "devkit"))
import orchestrator as o

tasks = [t for t in o.load("task_registry.json") if t["status"] != "done"]
full = "".join(p.read_text() for d in ("docs", "devkit/memory") for p in sorted((ROOT / d).glob("*")) if not p.name.startswith("TOKEN_"))
compact = json.dumps(o.load("project.json"))
a = [o.estimate_tokens(full + json.dumps(t)) for t in tasks]
b = [o.estimate_tokens(compact + json.dumps(t)) for t in tasks]
c = [o.build_context(t)["estimated_tokens"] for t in tasks]
for name, v in (("A full project", a), ("B compact project", b), ("C task-specific", c)):
    print(f"{name}: mean {sum(v) / len(v):.0f}, total {sum(v)} over {len(v)} tasks")
