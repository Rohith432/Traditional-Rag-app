# User guide

Add your documents, ask about them in your own words, and check every answer against the passage it came from.

## Sign in

Open the address you were given and enter your access key. You stay signed in until you close the browser tab. You see only the
documents added with your own key.

## Add files

1. Choose **Documents**, then **Add files**. You can also drag files onto that box.
2. Each file shows **Waiting** or **Processing**, with a moving bar.
3. When it shows **Ready**, you can ask about it.

You can add PDF, Word, Excel, PowerPoint, text, Markdown, web page, CSV, JSON, XML and code files, and images of text. Add up to
20 files at a time. The size limit is shown in the box and covers all the files you add together.

Scanned pages and images are read with text recognition, which can misread numbers. The document then shows a note asking you to check
them. Scans are read as English unless the person running the app has set other languages.

Text in pictures inside Word, Excel, PowerPoint and PDF files is read the same way. Small icons are skipped, and the document names any
picture that could not be read. Word's automatic clause numbers are included, so you can ask about "clause 4.2".

If a file shows **Failed**, the reason is below its name. Common ones are a password, a damaged file, or no text to read.

**Details** shows the type, size, date added, version and embedding model. The embedding model is what lets search match meaning as
well as exact words.

## Ask

Choose **Ask**, type a question and press Enter. Shift and Enter starts a new line. On a phone, use the **Ask** button.

- Ask one thing at a time, in a full question.
- Use the names, codes and dates that appear in the document.
- Repeat the subject every time. Each question stands alone, so "and for part-time staff?" will not work.
- Choose a file type or a document below the box to look only there.

Results disappear when you reload the page, so copy anything you want to keep.

## Search without an answer

Choose **Search** above the box to get the matching passages only. No answer is written. Use it to find where something is written, or to
read the source yourself. If no answer model is set up, search is the only choice.

Search usually returns something even when nothing fits well. Read the passages before relying on them.

## Check an answer

The small numbers in an answer are citations. Select one to open the passage it points to. Each source shows:

- the document, with the page and section when the file has them
- the exact passage
- scores, which only put passages in order and are not a measure of truth

Sources marked "not cited" were given to the model but not used as evidence.

**Open** shows the original PDF or image in a new tab. If your browser cannot show PDFs, you see only **Download**. Other file types are
always downloaded.

### What the warnings mean

| Warning | What to do |
|---|---|
| Not found in the cited text, so check them | The answer has a number the cited passage does not. Check it in the original |
| This answer has no valid citation | Do not rely on the answer |
| Found only in the text around the cited passage | The number is in nearby text the model also read. Open the surrounding text and check it |
| No source is given for | That sentence has no citation. Treat it as unsupported |
| The model cited a source that does not exist | That citation was removed. Check the sentence it was in |
| The answer was cut off at the length limit | Ask a narrower question |
| Vector search was unavailable | Only exact words were searched. Try again later |
| Reranking was unavailable | The passages may be in a less useful order |

"I could not find this in your documents" means the passages found did not answer the question. Try the words the document uses, or use
**Search** to look yourself.

A citation shows where a statement was taken from. It does not prove that the model understood it correctly. The app's own check of figures catches
many mistakes, not all. Check anything important.

**Show steps** adds the passages considered, their scores and the time each step took. Turn it on before you ask.

## Replace, re-index and delete

- **Replace** puts a new file in place of the old one. The old version stays searchable until the new one is ready, or if the new one fails.
- **Re-index** processes the same file again. Use it when a note says the embedding model is different.
- **Delete** removes the document, its passages and the stored file. It cannot be undone here.

## What it cannot do

- It does not search the web or use anything outside your documents.
- It reads only the few best passages, so it cannot reliably summarise a whole document, count across many files or list everything.
- It does not understand pictures, charts or drawings, only the text in them.
- It does not remember earlier questions.
- It cannot change your files.
- It can be wrong. A document can also contain text meant to mislead the model, so be careful with files from strangers.

Questions and passages may be sent to an outside model provider. Ask whoever runs the app which one is used before adding
confidential files.
