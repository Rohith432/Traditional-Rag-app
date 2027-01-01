# Security

| Threat | Protection | Tested |
|---|---|---|
| Reading another user's documents | Every query filters by owner inside SQL, including vector search | Yes |
| Use without a key | All data endpoints need a key, compared in constant time; the server will not start without keys unless `RAG_AUTH=off` | Yes |
| Instructions hidden in a document | Document text goes only in the user message, inside tags with a random name; citations are checked in code | Structure only |
| Script in a file, file name or answer | Uploaded HTML is never served as a page; the interface shows text only; strict content policy | Yes |
| Malicious files | Type checked against content, size, page and unzip limits, no XML entities, conversion timeouts | Yes |
| Overuse | Per-user rate limit; upload size limit | Yes |
| Leaked provider keys | Read from the environment, hidden in logs and errors | Yes |

Audit entries record who did what and when, never the question text.

## Known limits
- **Prompt injection is reduced, not solved.** No real model has been tested against the attack documents yet.
- Uploads are not scanned for malware.
- Parsing runs inside the server process. A hostile file that gets past the limits could slow or stop it. Isolate parsing
  before accepting files from strangers.
- Keys do not expire, and files are not encrypted by the app. Use HTTPS and encrypted storage when deploying.
- The rate limit is kept in memory, so it suits one server process.
- Document passages and questions are sent to the model providers you configure. Check their data terms first.
