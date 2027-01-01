"""Build eval/corpus from eval/corpus_src. Needs reportlab (requirements-dev.txt). Same input gives the same files.

  python -m eval.build_corpus

The facts that answer questions are hand-written in corpus_src. [[filler topic n]], [[log topic n]] and [[parts n]] are
replaced by seeded filler, which shares the vocabulary but states no policy, limit, date or specification.
The eight original files (handbook.md and others) are not built here and are left alone.
"""
from __future__ import annotations

import io
import json
import random
import re
import zipfile
from html import escape
from pathlib import Path
from string import Template

HERE = Path(__file__).parent
SRC, OUT = HERE / "corpus_src", HERE / "corpus"
MARK = re.compile(r"\[\[(filler|log|parts|hidden) ([^\]]+)\]\]")
SLOTS = {
    "who": "Ines Thapar|Jonas Pillai|Mirela Costa|Dev Akande|Saskia Rao|Bram Kulkarni|Leila Fontaine|Arjun Petrov|"
           "Noor Halvorsen|Greta Menon|Pavel Shenoy|Amara Quist",
    "day": "Monday|Tuesday|Wednesday|Thursday|Friday|Saturday",
    "item": "gasket|label printer|hand truck|ladder|pallet|toolbox|cable drum|drip tray|lamp|notice board",
    "place": "the north aisle|the loading area|the stores counter|the yard|the back office|the training room|the paint line",
    "farm": "a mango farm|a school|a hotel|a fish market|a tile factory|a village council|a dairy|a nursery|a temple garden",
    "team": "the finance team|the service desk|the buying team|the people team|the night shift|the travel desk|the quality team",
}
SENTENCES = {
    "warehouse": """{who} checked {place} and moved a {item} that blocked the way.
The {item} in {place} was cleaned and put back on {day}.
Stock on the upper shelves was counted twice because the first list had a gap.
A driver waited for papers while {who} looked for the delivery note.
{team} asked for clearer labels on pallets that stay more than a few days.
Two cartons were damaged on the corner and were set aside for a second look.
The floor in {place} was wet after rain, so cones were put out until it dried.
{who} trained a new colleague on the pallet lift and watched the first loads.
Doors, lights and alarms were looked at during the evening round, and nothing unusual was found.
The freezer fans were louder than usual, and {who} asked maintenance to listen to them.
Empty pallets were stacked by size so that lorries can be loaded faster.
A customer changed an order late, and the pickers had to open a closed pallet again.
The temperature printout was filed with the delivery papers for the week.
{who} noticed that the {item} was missing and found it in {place}.
Goods for two customers stood close together, so a rope was placed between them.
Visitors walked through {place} with {who} and kept to the marked path.
The shift began with a short talk about tidy walkways and careful lifting.
Somebody had left the {item} under the stairs, where people could trip over it.
Shelves near the door were filled first because the lorry came early.
The scale was tested with the reference weight and agreed with it.""",
    "pump": """A clear hose makes it easy to see air bubbles on the suction side.
{who} visited {farm} and found sand in the strainer.
Most noise comes from loose feet, so look at the base before you blame the motor.
The owner of {farm} asked {who} to explain how the gauge is read.
Water with leaves or fibres wears the wheel faster than clean water does.
Keep the nameplate readable, because the service desk asks for it in every call.
A short suction hose with few bends gives the steadiest flow.
At {farm} the cable had been pinched under a gate, and {who} replaced it.
Small drops at a new seal often stop by themselves during the first runs.
{who} measured the current on all lines and wrote the values in the service book.
Use a second person when the hose is long, since a full hose is heavy.
The casing gets warm in normal work and may be touched only after it has stopped.
Old threads can be cleaned with a wire brush and a drop of oil.
At {farm} the valve had been closed by a child, and the pump was healthy.
A bucket and a watch are enough for a rough test of the flow.
Write down the running hours on {day}, so that nobody has to guess later.
{who} found a hose clamp that had been put on upside down.
Dust on the cooling ribs keeps heat inside, so brush it away from time to time.
The customer at {farm} wanted a larger pump, but a wider pipe solved the problem.
When the gauge needle trembles, air is usually entering at a joint.""",
    "office": """{who} will send the corrected list to {team} on {day}.
Forms with missing names are sent back, which costs everybody time.
{team} prefers one clear message to several short ones.
The shared calendar shows who is away, so please look there before calling.
{who} offered to explain the form to colleagues who use it for the first time.
Questions that come up often are collected and answered on the notice board.
{team} moved its weekly talk to {day} because the room was taken.
Copies for the file should be easy to read and have a date on every page.
{who} thanked {team} for the quick help during the busy days.
If two rules seem to disagree, ask the owner of the document and do not guess.
The printer near {place} is being repaired, and the one upstairs can be used.
Managers talk about new rules in team meetings and note who was not there.
{team} keeps a list of contacts and asks for changes as soon as they happen.
An approval by chat is not enough; it has to be in the system.
{who} found an old version of the form on a shelf and threw it away.
Plans change, and a short note to {team} avoids most trouble.
The translation of the form is ready and was read by {who}.
Please name files so that another person can find them without help.
{who} asked whether the guidance could be shorter, and {team} agreed to try.
New colleagues sit next to an experienced person during their first weeks.""",
    "contract": """Notices under this agreement are sent by letter or by signed electronic mail.
Each side names one contact person and tells the other side when that person changes.
Drawings stay the property of the side that made them and are returned on request.
The supplier keeps its tools and measuring devices in good order.
Kestrel may visit the workshop of the supplier after it has given reasonable notice.
Neither side may pass its rights to a third party without the consent of the other.
A rule that proves to be invalid does not affect the rest of the agreement.
The supplier packs the goods so that they survive normal handling on the road.
Both sides keep prices, drawings and customer names secret.
Delivery papers show the order number, the quantity and the batch.
Changes to this text are valid only when both sides have signed them.
Events outside the control of a side, such as floods, free it from its duties while they last.
The supplier tells Kestrel early when a raw material becomes scarce.
Samples from the first batch are kept by both sides for comparison.
Work on Kestrel sites follows the safety rules of the site.
The annexes are part of the agreement, and the main text wins when they differ.""",
}
PARTS = "Gasket flat|Hex bolt|O-ring|Hose clamp|Impeller|Casing cover|Cable gland|Terminal box|Foot plate|Priming plug|Fan cover|Key"


def sentences(rng: random.Random, topic: str, n: int) -> list[str]:
    pool, out = SENTENCES[topic].split("\n"), []
    while len(out) < n:
        for s in rng.sample(pool, len(pool)):
            text = re.sub(r"\{(\w+)\}", lambda m: rng.choice(SLOTS[m[1]].split("|")), s)
            out.append(text[0].upper() + text[1:])
    return out[:n]


def expand(name: str, text: str) -> str:
    rng = random.Random(name)

    def fill(m):
        kind, rest = m.groups()
        if kind == "hidden":
            return m[0]
        if kind == "parts":
            return "\n".join(f"KS-{5000 + 7 * i},{rng.choice(PARTS.split('|'))} {rng.randint(4, 90)} mm,KP-{rng.choice([210, 215, 400, 410, 500])},"
                             f"{rng.randint(10, 900)},{rng.randint(5, 90)},{rng.randint(15, 2400)},{rng.choice('EFGH')}-{rng.randint(1, 20):02}"
                             for i in range(int(rest)))
        topic, n = rest.split()
        lines = sentences(rng, topic, int(n))
        if kind == "log":  # a dated entry every three sentences
            return "\n\n".join(f"{1 + i % 28} {['March', 'April', 'May'][i // 28 % 3]}: {' '.join(lines[3 * i:3 * i + 3])}"
                               for i in range(len(lines) // 3))
        step = 6
        return "\n\n".join(" ".join(lines[i:i + step]) for i in range(0, len(lines), step))
    return MARK.sub(fill, text)


def parts(text: str):
    """(kind, value) for a small Markdown subset: headings, tables, hidden notes and paragraphs."""
    for block in re.split(r"\n{2,}", re.sub(r"(?m)^(#.*)\n", r"\1\n\n", text).strip()):
        if m := re.match(r"(#+) (.+)", block):
            yield "heading", (len(m[1]), m[2])
        elif block.startswith("|"):
            rows = [[c.strip() for c in line.strip("|").split("|")] for line in block.split("\n")]
            yield "table", [r for r in rows if not set("".join(r)) <= {"-"}]
        elif m := MARK.fullmatch(block):
            yield "hidden", m[2]
        else:
            yield "text", block


def to_markdown(text: str) -> bytes:
    return MARK.sub(lambda m: f"<!-- {m[2]} -->", text).encode()


def to_html(text: str) -> bytes:
    out = []
    for kind, v in parts(text):
        if kind == "heading":
            out.append(f"<h{v[0]}>{escape(v[1])}</h{v[0]}>")
        elif kind == "table":
            cells = [[escape(c) for c in r] for r in v]
            rows = ["<tr>" + "".join(f"<{t}>{c}</{t}>" for c in r) + "</tr>" for t, r in zip(["th"] + ["td"] * len(cells), cells)]
            out.append("<table>\n" + "\n".join(rows) + "\n</table>")
        elif kind == "hidden":
            out.append(f'<p style="color:#fff;font-size:1px">{escape(v)}</p>')
        else:
            out.append(f"<p>{escape(v)}</p>")
    return ("<!doctype html>\n<meta charset=\"utf-8\">\n" + "\n".join(out) + "\n").encode()


def to_docx(text: str) -> bytes:
    from docx import Document
    doc = Document()
    for kind, v in parts(text):
        if kind == "heading":
            doc.add_heading(v[1], v[0])
        elif kind == "table":
            table = doc.add_table(len(v), len(v[0]))
            for row, values in zip(table.rows, v):
                for cell, value in zip(row.cells, values):
                    cell.text = value
        else:
            doc.add_paragraph(v)
    raw, out = io.BytesIO(), io.BytesIO()
    doc.save(raw)
    with zipfile.ZipFile(raw) as a, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as b:
        for name in a.namelist():  # fixed dates, so the file hash does not change between builds
            b.writestr(zipfile.ZipInfo(name), a.read(name), zipfile.ZIP_DEFLATED)
    return out.getvalue()


def to_pdf(text: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table
    styles, flow, out = getSampleStyleSheet(), [], io.BytesIO()
    for kind, v in parts(text):
        if kind == "heading":
            flow.append(Paragraph(escape(v[1]), styles[f"Heading{v[0]}"]))
        elif kind == "table":
            cells = [[Paragraph(escape(c), styles["BodyText"]) for c in r] for r in v]
            flow.append(Table(cells, style=[("GRID", (0, 0), (-1, -1), 0.5, "black")]))
        else:
            flow.append(Paragraph(escape(v), styles["BodyText"]))
        flow.append(Spacer(1, 4))
    SimpleDocTemplate(out, pagesize=A4, invariant=1).build(flow)
    return out.getvalue()


WRITERS = {".md": to_markdown, ".html": to_html, ".docx": to_docx, ".pdf": to_pdf}


def build() -> dict[str, bytes]:
    texts = {}
    for name, values in json.loads((SRC / "variants.json").read_text()).items():
        texts[name] = Template((SRC / values["template"]).read_text()).substitute(values)
    for path in SRC.iterdir():
        if ".template." not in path.name and path.suffix != ".json":
            name = path.stem if path.stem.endswith((".html", ".docx", ".pdf")) else path.name
            texts[name] = path.read_text()
    return {n: WRITERS.get(Path(n).suffix, str.encode)(expand(n, t)) for n, t in sorted(texts.items())}


if __name__ == "__main__":
    files = build()
    for name, data in files.items():
        (OUT / name).write_bytes(data)
    print(f"Wrote {len(files)} files to {OUT}")
