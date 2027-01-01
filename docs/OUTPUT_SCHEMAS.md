# Output schemas

The model writes one answer as cited text. Code builds two forms from it, so they cannot disagree. Ask for either with `format`.

| `format` | For | Returns |
|---|---|---|
| `machine` (default) | Programs and bots | The answer with positions, sources, checks and codes |
| `human` | People | The same answer as parts in reading order, plus `plain_text` for chat apps |
| `both` | An interface like ours | `{"human": …, "machine": …}` |

Exact definitions, as JSON Schema 2020-12: `/api/schemas/answer`, `/api/schemas/human-answer` and `/api/schemas/problem`.

## For programs

```json
{
  "schema_version": "1.2", "status": "partial", "finish_reason": "stop",
  "question": "What about probation?",
  "standalone_question": "What is the notice period during probation?",
  "answer": "It is 30 days [1].",
  "claims": [{"id": "c1", "start": 0, "end": 18, "text": "It is 30 days [1].", "source_numbers": [1], "check": "passed"}],
  "missing": ["Whether it can be paid instead"],
  "conflicts": [], "issues": [], "citations": [1], "sources": ["…"], "cached": false
}
```

Shortened: see the schema for every field.

**Start with `status`:**

| Status | Meaning | What a bot should do |
|---|---|---|
| `answered` | Cited, and the model reports nothing missing | Use it, after looking at `issues` |
| `partial` | Cited, but part of the question is not in the documents | Use it, and pass on `missing` |
| `uncited` | No valid source | Do not use it as fact |
| `not_found` | The documents do not answer it | Say so |
| `needs_clarification` | Nothing to search for, or a summary without a document | Ask the user; the question is in `answer`, and choices are in `suggestions` |
| `small_talk` | A greeting; nothing was searched | Reply normally |

- Positions count Unicode characters (code points), and `end` is exclusive. JavaScript strings count differently for some characters.
- `check: passed` means every figure is in a cited passage. **It does not mean the sentence is right.**
- `missing` and `conflicts` are what the model reported. Empty means none reported, not none exist.
- Use `issues[].code`, not the messages. Messages may change.
- `suggestions` are questions to offer next. Code builds them from file names and headings that were found, never the model.
- `intent_before_search` is set when the passages showed that another form of answer fits better.
- New fields can be added in any 1.x version. Ignore fields you do not know.

Errors use `application/problem+json` (RFC 9457) with a readable `detail`. For invalid requests, `detail` is now text; the list it used to
hold is in `errors`. `not_found` is a normal answer with HTTP 200, not an error.

## For people

Show the parts in this order and leave out empty ones: `notice`, `understood_as`, `assumption`, `answer`, `cautions`, `disagreements`,
`missing`, `next_steps`, `try_asking`, `sources`, `also_read`, `about`.

- `answer` is a list of blocks: paragraph, heading, bullets, steps or table. Put the text on the page as text, never as HTML.
- Steps carry their written `number`. Use it, because answers can skip or restart numbers.
- A piece with `cite` is a button that should open that passage in place.
- `try_asking` holds questions to show as buttons.
- There is no confidence percentage, because none could be justified. A check is mentioned only when it fails.

## While the answer is written

`POST /api/ask/stream` takes the same request and sends server-sent events:

| Event | Data | When |
|---|---|---|
| `reading` | `{"passages": 6}` | The search is done |
| `text` | `{"text": "…"}` | The next piece of the draft |
| `done` | What `/api/ask` returns | Last. Replace the draft with it |
| `error` | The same object as other errors | Last, instead of `done` |

**The draft is not checked.** A program should wait for `done`. An answer without a model call, such as a saved one, sends only `done`. If
the reader leaves, the server still finishes, and saves the answer if it belongs to a conversation. Lines that start with `:` keep the
connection open. One user can have four answers in progress; another gets status 429.

## Why it is built this way

- **The model does not write JSON.** Anthropic refuses citations and structured output together, and asking for a format can lower quality.
- **People rarely open citations**, so a failed check has to be visible without opening anything.

Sources and doubts are in [the research report](research/rag_conversations_prompts_schemas.md).
