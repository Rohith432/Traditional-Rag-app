# Security

| Threat | Protection | Tested |
|---|---|---|
| Reading another user's documents | Every query filters by owner inside SQL; each user has their own keyword index | Yes |
| Use without a key | All data endpoints need a key, compared in constant time; the server will not start without keys unless `RAG_AUTH=off` | Yes |
| Instructions hidden in a document | Document text goes only in the user message, inside tags with a random name; citations are checked in code | Structure only |
| Script in a file, file name or answer | Uploaded HTML is never served as a page; the interface shows text only; strict content policy | Yes |
| Malicious files | Type checked against content, size, page and unzip limits, no XML entities, conversion timeouts | Yes |
| A file that hangs, crashes or fills memory | Each file is read in its own process with time, memory and output limits; only that document fails | Yes, on Linux |
| Malware in a file | Optional scan with a program you choose, before the file is read | With stand-in scanners only |
| Overuse | Per-user rate limit on everything except viewing lists, details and files; uploads are refused by key and size before any of the file is read | Yes |
| Leaked provider keys | Read from the environment, hidden in logs and errors | Yes |

Audit entries record who did what and when, never the question text.

Deleting or replacing a document also removes saved answers, completed questions, cached answers and search vectors that could hold its text,
and overwrites its words in the database file. Earlier databases may still hold text deleted before this version. File names stay in the
audit log. Saved conversations and cached answers belong to one user and are never shared.

## How files are read
Each file is read in a separate process that ends with the file.

- **Time:** after `PARSE_TIMEOUT` seconds (120 by default) the process is stopped, along with LibreOffice and Tesseract if
  it started them. A parser that deliberately leaves its process group can escape this.
- **Memory:** `PARSE_MEMORY_MB` (2048 by default) applies to each process, not to the total. Two files are read at once,
  and each may start a converter, so allow for about four times this value. If the whole machine runs out, Linux is told
  to end a parsing process before the server.
- **Secrets:** the process is started without provider keys, access keys or proxy settings.
- **Results:** they come back as JSON, at most 100 MB, and every field is checked.

The upload is kept in a private temporary folder while it is read. If the server itself is killed, that folder can remain.

## Malware scanning
Set `MALWARE_SCAN_COMMAND` to a scanner installed on the server, for example `clamscan --no-summary`. The file path is added
at the end, and no shell is used. The scan has its own time limit, also `PARSE_TIMEOUT`.

| Exit code | Result |
|---|---|
| 0 | Clean: the file is read |
| 1 | Infected: the document fails |
| Anything else, a timeout, or a scanner that cannot start | The document fails, so a broken scanner never lets files through |

The scanner must be able to read a file that only the server's user can open. With `clamdscan`, add `--fdpass`. An infected
new upload is not read, but its stored copy stays until the document is deleted. No real scanner has been tested with the app.

## Known limits
- **Completing a follow-up** uses earlier answers, which may repeat text from a document. Code refuses a completion that adds instructions,
  figures or new words, but no real model has been tried.
- **Prompt injection is reduced, not solved.** No real model has been tested against the attack documents yet.
- **The parsing process is limited, not locked in.** A file that takes control of a parser runs as the same system user as
  the server. It could use the network, read the database, or read the server's own environment, including provider keys.
  Before accepting files from strangers, run the app in a container with restricted outgoing network access.
- Files are not scanned for malware unless you set a scanner.
- Memory and processor limits work only on Linux in full. macOS may ignore the memory limit, and Windows has only the
  time limit for the main parsing process.
- Keys do not expire, and files are not encrypted by the app. Use HTTPS and encrypted storage when deploying.
- The rate limit is kept in memory, so it suits one server process.
- Document passages and questions are sent to the model providers you configure. Check their data terms first.
