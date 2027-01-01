# To do

Task status: `devkit/memory/task_registry.json`. Summary: `docs/CHECKPOINT.md`.

## On hold: needs real models
- [ ] Compare embedding models, rerankers and prompts (E2, E4, E5), and check answers, citations and abstention
- [ ] Try the two documents with hidden instructions against a real model
- [ ] Compare the new prompt with the old one, and check follow-up completion with a small model
- [ ] Compare RRF k=10, weighted fusion and parent-child with the defaults, then confirm once on the test split

## Known gaps
- [ ] Intent rules are English only and miss some wordings; those questions are searched normally
- [ ] The figure check can flag unusual step numbers
- [ ] Comments on Excel cells are named in a warning but not read
- [ ] Pictures in EMF, WMF and SVG format are named in a warning but not read
- [ ] Run parsing in a locked-down container before accepting files from strangers
- [ ] Check that PDFs open in a desktop browser; the test browser has no PDF viewer
- [ ] Have a person review the evaluation questions
- [ ] Read the source of the two public RAG skills; only their listings were read
