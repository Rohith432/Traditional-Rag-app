# To do

Task status: `devkit/memory/task_registry.json`. Summary: `docs/CHECKPOINT.md`.

## On hold: needs real models
- [ ] Compare embedding models, rerankers and prompts (E2, E4, E5), and check answers, citations and abstention
- [ ] Try the two documents with hidden instructions against a real model
- [ ] Compare RRF k=10, weighted fusion and parent-child with the defaults, then confirm once on the test split

## Known gaps
- [ ] Automatic clause numbers in Word, and pictures inside Office files
- [ ] Keyword search in languages written without spaces, such as Chinese
- [ ] Run parsing in a locked-down container before accepting files from strangers
- [ ] Check that PDFs open in a desktop browser; the test browser has no PDF viewer
- [ ] Have a person review the evaluation questions
- [ ] Read the source of the two public RAG skills; only their listings were read
