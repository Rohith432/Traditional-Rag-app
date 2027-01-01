# Public RAG skills reviewed

Reviewed 1 January 2027. Nothing was installed or run.

**What was and was not read.** The raw GitHub files for both skills could not be opened: the request needed a permission that was not given
in time. The verdicts below rest on registry pages, which are third-party copies. They are provisional and do not count as a source review.

| | rag-architect | rag-engineer |
|---|---|---|
| Repository | alirezarezvani/claude-skills | sickn33/agentic-awesome-skills |
| Page read | [skills.sh](https://skills.sh/alirezarezvani/claude-skills/rag-architect) | [claudeskills.info](https://claudeskills.info/skills/sickn33/agentic-awesome-skills/rag-engineer/) |
| How much was visible | Opening and first three rules; the rest was cut off | What appears to be the full text, without its frontmatter |
| Correctness | Good rules: end every design with an evaluation, choose chunking by running it on real documents, do not state model names or prices as current | Mixed. Hybrid search, and reranking 20 to 50 candidates down to 5, fit our evidence. It lists semantic chunking as a main pattern, which R04 and R05 do not support. No sources given |
| Upkeep | First seen 18 March 2026; last update not shown | Updated 27 July 2026 |
| Licence | Not shown | MIT, according to the page |
| Security | Ships Python tools, whose code was not read. The registry shows three automated scans passed | The text describes no code, network use or credentials. No scan shown |
| Popularity (repository) | 31.8K stars | 55,959 stars |
| **Verdict** | **Do not adopt.** Unread scripts and unknown licence | **Do not adopt.** General advice without evidence or numbers for our case |

Stars count the whole repository, not the skill, and say nothing about correctness. An automated scan does not replace reading the scripts.

## What we use instead

`skills/rag-change/SKILL.md` is a short skill for this project. It shares one principle with rag-architect: a design without measured
retrieval is only a hypothesis. The steps come from this project's own decisions and tools, and no text was copied.

## Before adopting either one

1. Read `SKILL.md` and every script at a fixed commit, not a moving branch.
2. Confirm the licence in the repository itself.
3. Check scripts for network calls, file writes outside the project, and reading of environment variables.
4. Show that it gives a better result here than `rag-change` does.
