# Token usage report

Measured totals come from the session, which reports one number per agent: input, cached input and output together. It gives no split and
no price, so **cost and cache rate are unknown**. The main session's own use is not reported either.

## Agents used to finish the project

| Agent | Task | Tokens, measured | Tool calls | Time |
|---|---|---|---|---|
| Retrieval | T07 | 115,290 | 10 | 4.3 min |
| Security | T16 | 111,174 | 14 | 7.5 min |
| Evaluation | T04 | 178,857 | 17 | 9.4 min |
| Research | T17 | 147,543 | 45 | 6.1 min |
| Frontend | T18 | 169,677 | 30 | 9.0 min |
| Review | T19 | 174,255 | 22 | 9.2 min |

The Retrieval and Security agents were resumed to fix what the review found. Their further use was not reported to us.

## Context trial

One task, a small file parser, given to three agents at once with the same instructions and 10 hidden tests. Only the context differed.

| | A: everything | B: compact project | C: task-specific |
|---|---|---|---|
| Context given, estimated | 21,596 | 982 | 1,406 |
| Total tokens, measured | 94,167 | 55,410 | 56,509 |
| Time | 32 s | 33 s | 33 s |
| Extra project files read | 2 | 2 | 1 |
| Hidden tests passed | 10 of 10 | 10 of 10 | 9 of 10 |

- Smaller context used about 40% fewer tokens in the same time.
- C was no cheaper than B. C's record did not include the existing parser file, so the agent had to find it. **Task records should list an
  example to follow as an input.**
- C's failed test was about INI sections with no keys. The task did not say what to do; C kept an empty block, A and B dropped it. That is a gap in the
  task's wording, not proof that C's context was worse.
- About 50,000 tokens seem to be the fixed cost of starting any agent. **Starting fewer agents saves more than trimming context.**

This is one run of one task. It shows the size of the saving, not that quality is unaffected in general. No research or task was repeated in
the trial.

## Estimated context for the original plan

Four characters per token, over the 13 tasks open at the time: everything 8,307 per task, compact 692, task-specific 402.
