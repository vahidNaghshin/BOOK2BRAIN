# Audit B — Structure detection, paragraph/passage segmentation, context preparation

Read-only audit. All paths relative to the repo root. Every file listed in the inventory was read in full.
Behaviour marked "repro" was reproduced with side-effect-free scripts (`b_probe.py`, `b_probe2.py` in this directory;
pure functions only, no DB / network / LLM). No tests, migrations or app processes were run.

## 1. Per-file inventory

| File | Responsibility | Key classes / functions | Callers | Status |
|---|---|---|---|---|
| app/structure/detector.py (196) | Orchestrates the pure pipeline: TOC -> headings -> metadata -> optional LLM -> hierarchy -> paragraphs -> validation | `StructureDetector.detect`, `_first_structural_index`, `_toc_issues` | `StructureService.detect_structure` | Working; pure |
| app/structure/heading_detection.py (415) | Scores every block as a heading candidate (additive signals), running-header filter, consistency pass | `detect_headings`, `_score`, `_running_header_keys`, `_title_line_after`, `_adjust_for_consistency`, `HeadingCandidate` | detector | Working; English/Latin-centric |
| app/structure/numbering.py (254) | Regex parsing of "Chapter 1", "1.2.3", roman, word numbers; keyword headings (Preface, References...) ; caption test | `parse_heading`, `match_keyword`, `HeadingPattern.explicit_rank`, `looks_like_caption`, `normalise_for_match` | heading_detection, toc, front_matter, hierarchy, validation, llm | Working; English only |
| app/structure/toc.py (132) | Finds TOC region/entries so TOC lines are not headings and can corroborate headings | `detect_toc`, `_entries_of`, `_ENTRY` | detector | DEFECT (B-02) |
| app/structure/typography.py (77) | Body line height estimate from bbox area, height ratio, size clustering, caps tests | `body_line_height`, `height_ratio`, `cluster_ratios` | heading_detection, front_matter, detector | Working (bbox-height proxy, no font data) |
| app/structure/front_matter.py (305) | Title / subtitle / author / copyright guess from opening blocks | `detect_metadata`, `MetadataGuess` | detector | Working; heuristic |
| app/structure/llm.py (288) | Optional LLM classification of *ambiguous* candidates only; stdlib urllib OpenAI-compatible client | `apply_llm_classification`, `OpenAICompatibleClassifier`, `classifier_from_settings`, `SYSTEM_PROMPT` | detector, StructureService | Working; off by default; own client (not the extraction model layer) |
| app/structure/hierarchy.py (467) | Ranks, node types, front/body/back phases, parent stack, block ownership, page/offset ranges | `build_hierarchy`, `assign_ranks`, `_node_type`, `_finish`, `_single_root` | detector | DEFECT (B-03) |
| app/structure/paragraphs.py (165) | Blocks -> paragraphs per node; cross-page join; list runs; metadata (block spans, bboxes, equation ids, figure/table refs) | `build_paragraphs`, `continues_paragraph`, `_combine`, `_make_paragraph` | detector | Working; limits B-09/B-15 |
| app/structure/segmentation.py (508) | Passage chunking: split oversize paragraphs, glue groups, pack to target, overlap, metadata | `SegmentationConfig`, `generate_passages`, `segment_node`, `_pieces_for`, `_group`, `_pack`, `_overlap_from`, `split_sentences`, `chunk_spans` | StructureService, ui/structure (config) | Working; B-05/06/07 |
| app/structure/tokenizer.py (83) | Token counters: approx (chars/4), words, whitespace, tiktoken (optional, not installed) | `build_tokenizer`, `ApproximateTokenizer` | segmentation | Working; heuristic by default |
| app/structure/validation.py (423) | Structured issues for hierarchy, pages, content conservation, passage coverage/overlap | `validate_structure`, `validate_passages`, `_validate_node_passages` | detector, StructureService | Working; one false-positive ERROR (B-06) |
| app/structure/tree.py (84) | UI tree helpers | `visible_rows`, `descendant_ids`, `ancestor_ids`, `default_expanded` | ui/structure, ui/passages | Working |
| app/structure/models.py (247) | Dataclasses + NodeType enum (22 types) + rank constants | `NodeType`, `SourceBlock`, `DocumentText`, `NodeDraft`, `ParagraphDraft`, `PassageDraft`, `PassagePart` | all | Working |
| app/services/structure_service.py (454) | Transactional service: load blocks, detect, segment, validate, replace rows, analysis record; regenerate passages | `detect_structure`, `regenerate_passages`, `_load_text`, `get_overview`, `passage_context` | pipeline_service.py:306, ui/structure.py:139,183, ui/passages | Working; B-01, B-12 |
| app/repositories/structure_repository.py (303) | Delete-and-insert writes, reads, counts | `replace_structure`, `replace_passages`, `passages`, `adjacent_passage` | StructureService | Working; destructive replace by design |
| app/repositories/passage_repository.py (187) | Read-only passage access for extraction: scopes, neighbours, chapter/section lookup, outline | `select`, `neighbours`, `source_of`, `subtree_ids`, `outline` | knowledge_extraction_service, ContextPreparer | Working; B-13/B-14 |
| app/services/context_preparation.py (82) | Builds ExtractionRequest (target + neighbours + source) and fits it to the window | `ContextPreparer.prepare`, `passage_input`, `source_info` | knowledge_extraction_service.py:519,597,828,834 | Working; B-04 |
| app/extraction/context.py (85) | Budget + neighbour dropping | `fit_context`, `input_budget`, `estimate_tokens`, `describe` | context_preparation.py:74, extraction/service.py:133 | Working |
| database/models/structure.py (260) | ORM: structural_nodes, paragraphs, passages, passage_paragraphs, structure_analyses | — | repositories | Working; no content hash / version columns |
| app/ui/structure.py (540) | Structure page: detect/re-detect, passage settings + regenerate, tree, node detail, paragraphs, passages, details, warnings | `render_structure_page` | app navigation | Working; view-only for structure |
| app/ui/passages.py (320) | Passage viewer: chapter/section pickers, list, single passage with provenance | `render_passages_page` | app navigation | Working; view-only |

## 2. Reconstructed flow

1. Entry: `StructureService.detect_structure` (structure_service.py:157) from the pipeline (pipeline_service.py:306, `require_completed=False`) or the UI button (ui/structure.py:139). Takes `SELECT ... FOR UPDATE` on the document (274-285).
2. `_load_text` (304-341): all `ExtractedBlock` rows by `sequence_number`; builds `SourceBlock`s; offsets computed on the fly as running `len(row.text) + 2` (a virtual "canonical text" = blocks joined by "\n\n"; never stored). bbox, `heading_level`, `pages` -> `last_page`, equation ids by block.
3. `detect_toc` (toc.py:92): "Contents" keyword block followed by >=3 entry-like lines (title + trailing number/roman) within the first max(60, 35%) blocks; plus dot-leader lines anywhere. Region blocks are excluded from heading candidates.
4. `detect_headings` (heading_detection.py:211): candidates are blocks of type heading/paragraph/other/list, <=160 chars, not digits/URL/caption, not repeated on >=3 nearby pages (running headers). Additive score (115-208): parser heading +0.45/0.55, label pattern +0.65, decimal +0.35, keyword +0.50, shape, bbox-height ratio vs body (+0.10..0.30), centred, first on page, followed by body, isolated, in TOC +0.25; negatives for sentence-like/math/lowercase. "CHAPTER 1" + next title line merged (345-367). Consistency pass: numbering sequence +0.20, shared style +0.10. Thresholds accept 0.70 / reject 0.45.
5. `detect_metadata` (front_matter.py:114): title/subtitle/author/copyright from the first 15 pages / 60 blocks; candidates touching those lines are dropped (detector.py:88-96).
6. Optional LLM (detector.py:99-110 -> llm.py:174): only when `STRUCTURE_LLM_ENABLED`; only `status == "ambiguous"` candidates; first 60; batches of 15; each with text, page, previous accepted heading, 240-char before/after snippets, signals, score. Output validated: pydantic `LlmDecision`, id in range, classification in allowed set (NodeType minus book_title/front/back) or `not_heading`, proposed title must be contained in the original text; confidence >= 0.70 promotes to accepted. Any failure => warning issue, deterministic result kept.
7. `build_hierarchy` (hierarchy.py:207): `assign_ranks` (explicit numbering first: part 10, chapter 20, decimal depth 20+10*(d-1); unnumbered styles interpolated); `_node_type`; synthetic `book_title`, `copyright`, `front_matter`, `back_matter` containers; parent resolution with a rank stack; one-way phases front -> body -> back. No headings => single `other_heading` root (365-388).
8. `_finish` (401-467): sequence, level, block ownership ("most recently started node"; heading blocks owned but not body), subtree page ranges and offsets.
9. `build_paragraphs` (paragraphs.py:134): per node, consecutive blocks; `paragraph` blocks joined across a page break only if next page == page+1 and (prev ends "-"/"," or (no terminal punctuation and next starts lowercase)); consecutive `list` blocks become one list paragraph; table/equation/caption/heading/other are individual paragraphs. Multi-block paragraphs record `block_spans` and `offsets_exact=False`.
10. `validate_structure` (validation.py:56): ids, order, levels, cycles, child-in-parent, numbering gaps/dupes, pages, block coverage (missing/duplicated), paragraph text == source blocks (whitespace-squashed), empty nodes.
11. `generate_passages` (segmentation.py:489): per node in order, never across nodes. `_pieces_for` splits paragraphs > max (sentences for prose, lines for lists; tables only when > 2x max, by rows; equations never). `_group` glues equation<->neighbours, captions, colon-introduced equation/table/list. `_pack` fills to target 750 (min 500, max 1000), merges a short tail. `_overlap_from` prepends trailing paragraphs/sentences of the previous passage of the same node (target 90, cap 112 tokens), paragraph kind only.
12. `validate_passages` (validation.py:314): order, token count, pages, links, per-node text conservation (bodies after `overlap_chars` == paragraphs), overlap provenance and size, over/undersize.
13. Persistence in one transaction (structure_service.py:195-209): `DELETE structural_nodes WHERE document_id` (cascade paragraphs/passages/links) then bulk inserts in batches of 1000; `DELETE passages` then inserts; `StructureAnalysis` upsert (summary, issues, passage_config); commit. On error: rollback, failure recorded separately.
14. `regenerate_passages` (228-264): rebuild drafts from stored nodes/paragraphs, re-segment with a new config, `replace_passages` only.
15. Extraction-time context (context_preparation.py:58): `PassageRepository.neighbours` (+/- `extraction_context_passages`, default 1, by `document_sequence`, same document) ; each passage rendered as `<passage id role pages chapter section>` + full stored text (prompts.py:103-114); optional book line (title/subtitle/author/publisher/year). `fit_context` (extraction/context.py:41): budget = (context_window - max_output_tokens) * (1 - 0.1); estimate = len/chars_per_token + 1; drops furthest neighbours alternately; target never truncated; if still too big `fits=False` -> extraction/service.py:138 fails with `context_window_exceeded`.

## 3. Numeric parameters

| Parameter | Value | Where |
|---|---|---|
| target / min / max tokens | 750 / 500 / 1000 | segmentation.py:49-51; config.py:78-80 |
| overlap ratio | 0.12 (allowed 0-0.4) | segmentation.py:52,61; config.py:83 |
| overlap target / cap | round(750*0.12)=90 / int(750*0.12*1.25)=112 tokens | segmentation.py:64-71 |
| tokenizer | "approx", 4.0 chars/token; tiktoken `cl100k_base` optional (not installed in .venv) | segmentation.py:53-55; tokenizer.py:26-32; config.py:85-87 |
| table split factor | 2.0 x max (tables <= 2000 tokens kept whole) | segmentation.py:56,219; config.py:89 |
| short tail merge | last chunk < 0.3 x limit; last passage < min | segmentation.py:177,312 |
| heading accept / reject | 0.70 / 0.45 | detector.py:55-56; config.py:61-62 |
| max heading length | 160 chars | heading_detection.py:39 |
| running header | same text on >=3 pages with gaps <=2 | heading_detection.py:104-111 |
| size clusters tolerance | 8% | typography.py:48 |
| TOC | >=3 entries, blank run <=2, search first max(60, 35%) blocks | toc.py:22-23,95 |
| front matter window | 15 pages / 60 blocks | front_matter.py:18-19 |
| LLM | max 60 candidates, batch 15, timeout 60 s, snippet 240 chars, temperature 0 | config.py:73-75; llm.py:52,112 |
| metadata auto-fill | off; min confidence 0.8 | config.py:65-66 |
| low confidence | 0.6 | validation.py:27 |
| insert batch | 1000 rows | structure_repository.py:22 |
| context neighbours | 1 each side (0-10) | config.py:102 |
| context safety margin | 0.1 | config.py:103 |
| context token estimate | int(len/cpt)+1, cpt = passage_chars_per_token | extraction/context.py:21-22; extraction/settings.py:48 |
| UI page sizes | paragraphs 10, passages 5 (structure), 10 (passages page) | ui/structure.py:32-33; ui/passages.py:27 |

## 4. Findings

Priority: P0 data loss / trust-breaking; P1 wrong results on common input; P2 quality/robustness; P3 minor.

### Defects

**B-01 (P0, data integrity, CONFIRMED for the cascade; downstream effect INFERRED)**
structure_repository.py:70-72 and :121 delete all nodes/passages of the document; new rows get fresh `uuid4` ids
(hierarchy.py:236, paragraphs.py:117, segmentation.py:461). `knowledge_unit_passages.passage_id` and
`knowledge_relationship_passages.passage_id` are `ON DELETE CASCADE` (database/models/knowledge.py:416-418, 542-544);
`knowledge_units.chapter_node_id/section_node_id`, executions, attempts, passage records, equation sources are `SET NULL`
(knowledge.py:90, 174, 250, 331-334, 565, 672-674). `StructureService` has no check for existing knowledge
(structure_service.py:157-264) and the UI runs both actions on a single click with no confirmation
(ui/structure.py:138-139, 168-183); the captions (141-144, 152-155) say only structure/paragraphs/passages are replaced.
Also the pipeline re-runs detection on reprocessing (pipeline_service.py:306). Result: one click on "Regenerate passages"
or "Detect structure again" removes every source link (quote, page, passage) of every knowledge unit of that document,
irrecoverably. No test covers knowledge survival (no `detect_structure`/`regenerate_passages` reference in knowledge/extraction tests).

**B-02 (P1, structure, CONFIRMED by repro)**
toc.py:17-20: `_ENTRY` accepts any line ending in whitespace + 1-4 digits or `[ivxlc]{1,6}`, so "CHAPTER 1", "Part I",
"Appendix C" parse as TOC entries. toc.py:106-116 keeps extending the region while blocks parse, and the
`block_type == "heading"` stop is only evaluated when the block did *not* parse. A bare label heading immediately after
the contents list is absorbed into the TOC region and skipped by heading detection (heading_detection.py:244).
Repro: Contents + 3 entries + "CHAPTER 1" / "Introduction" / body + "CHAPTER 2" / "Methods": region = [1,2,3,4];
chapter 1 is lost (its title becomes an `introduction` node inside Front Matter, no number), only chapter 2 is a chapter.

**B-03 (P1, structure, CONFIRMED by repro)**
hierarchy.py:333-337: the first chapter-rank back-matter-type heading switches to phase "back" permanently; there is no
transition back. `_is_back_start` (181-184) fires for bibliography/notes/glossary/index/appendix/about_author/acknowledgement
keywords (numbering.py:222-226 includes "references", "notes", "further reading", "sources").
Repro: "Chapter 1 / References / Chapter 2 / References / Chapter 3" at the same parser heading level => chapters 2 and 3
become children of "Back Matter". When the per-chapter heading is one level lower it works (stays a section).
Affects edited volumes and any book whose parser flattens heading levels. Only a `duplicate_node` warning is raised.

**B-04 (P1, extraction quality, CONFIRMED)**
Overlap text is stored inside `Passage.text` (segmentation.py:422-424) and its length only in metadata `overlap_chars`.
No code outside app/structure and the two UI pages reads `overlap_chars` / `is_overlap` (grep). `ContextPreparer.passage_input`
sends `passage.text` whole (context_preparation.py:49-51) and prompts.py:114 renders it. With the default of 1 neighbour
the previous passage is also sent in full, so the ~90-112 overlap tokens appear twice in the prompt, and the repeated
sentences are presented as part of the *target*, so the same statement can be extracted from two consecutive passages.
The module docstring (segmentation.py:13-14) says the overlap is "recorded so downstream steps can skip the repeated text" — nothing does.

**B-05 (P1, chunking, CONFIRMED by repro)**
segmentation.py:256-257 attaches every equation to the preceding group; :269-270 glues whatever follows an equation
(paragraph/list/equation/caption) to it. Alternating text/equation/text/equation therefore forms one unbounded group,
and `_pack` (280-306) never splits a group. Repro: 20 x (paragraph ~100 tokens + equation) => a single passage of 2074
tokens (2x max), flagged only as INFO `oversized_passage` ("equation_context"). In a derivation-heavy textbook whole
sections become single passages of arbitrary size; with a small-window model this ends as `context_window_exceeded`
(extraction/service.py:138).

**B-06 (P2, validation, CONFIRMED by repro)**
segmentation.py:381-386 budgets overlap by summing per-sentence counts; validation.py:401-403 re-counts the joined text.
With the ceil-based approx tokenizer (tokenizer.py:32) the two differ. Repro: a long paragraph of 16-char sentences =>
recorded overlap 119 tokens vs cap 112 => ERROR `overlap_exceeds_policy` on every passage. Spurious ERROR-severity issues
inflate the "Errors" metric (ui/structure.py:204, 212).

**B-07 (P2, chunking / i18n, CONFIRMED by repro)**
segmentation.py:43: a sentence must start with `[A-Z0-9]`. "Élan ... . Über ...", Cyrillic, Greek etc. are never split
at sentences; oversize paragraphs then go to `_hard_split` at word boundaries (129-140), i.e. mid-sentence. Text without
spaces (CJK) cannot be split at all: 9000 chars => one 2250-token "unsplittable" passage. Also "This is A. Then B" is not
split (single-letter rule, line 116). Abbreviation list is English (39-42).

**B-08 (P2, sizing, CONFIRMED)**
Default token count is `ceil(chars/4)` (tokenizer.py:26-32, config.py:85-86), not a model tokenizer. `tiktoken` is optional
and not installed in `.venv` (import fails); `cl100k_base` is an OpenAI encoding and does not match Bedrock/Claude models.
Equations/LaTeX, tables and code tokenise far denser than 4 chars/token, so "1000 tokens" can be materially more.
The same ratio feeds the context-window estimate (extraction/settings.py:48, extraction/context.py:21-22); the 10% margin
is the only protection. The UI offers "tiktoken" (ui/structure.py:36), which ends in a handled error message.

**B-09 (P2, paragraph reconstruction, CONFIRMED by repro for the join; parser side INFERRED)**
Only 7 block types exist (database/models/extracted_block.py:27). Footnotes, code and anything else arrive as `other`
(app/parsing/docling_mapping.py:127-131) and become ordinary `other` paragraphs in reading order (paragraphs.py:150),
treated as prose by segmentation (`_PROSE_KINDS`, segmentation.py:37). A footnote between the two halves of a page-split
paragraph prevents the join (paragraphs.py:151 requires the immediately preceding block to be a paragraph) and is
embedded mid-sentence in the passage. There is no footnote, figure or header/footer concept at this layer; pictures are
dropped by the parser, running headers are only prevented from becoming headings (heading_detection.py:259-261) and
otherwise stay as body text if the parser emitted them.

**B-10 (P2, traceability, CONFIRMED)**
Offsets are positions in a virtual text built at load time (structure_service.py:309-332: blocks joined by "\n\n") that is
never stored. They are therefore relative to the normalised extracted block text, not the raw file. Paragraph offsets are
exact only for single-block paragraphs (paragraphs.py:127-129; tested at tests/test_structure_paragraphs.py:121).
Passage offsets (segmentation.py:470-471) are the first piece's start and last piece's end, include the overlap, and
`text != canonical[start:end]` (paragraph separator differs, multi-block paragraphs joined by space). No validation rule
checks any offset and nothing outside this subsystem reads them (grep: only schemas/repository/service). If the document is
re-extracted the stored offsets silently refer to the old text; only an "outdated" banner is shown (structure_service.py:88-93).
Page ranges and bboxes, by contrast, are copied from blocks and validated.

**B-11 (P2, stability, CONFIRMED)**
No deterministic ids and no content hash: `Passage` has no hash/version column (database/models/structure.py:139-183);
ids are random per run. Identical re-runs produce identical text but new ids, so nothing downstream can be re-linked (see B-01).

**B-12 (P2, transactions, CONFIRMED)**
The row lock taken at structure_service.py:172 is held while `detector.detect` runs (185), which, when the LLM is enabled,
makes up to ceil(60/15)=4 synchronous HTTP calls with a 60 s timeout each (llm.py:129, 223-227) inside the open transaction.
No retry/backoff; a failed batch simply stays deterministic (good), but the DB transaction and Streamlit request are blocked.

**B-13 (P2, context, CONFIRMED)**
Heading text is not part of passage text (heading blocks are consumed: hierarchy.py:431-434, paragraphs.py:139-141).
The LLM sees only `chapter=` and `section=` attributes, resolved by `source_of` (passage_repository.py:148-158) using
`CHAPTER_TYPES = ("chapter",)` and `SECTION_TYPES = ("section","subsection")` (18-19). Passages under appendix,
introduction, preface, part, other_heading (ambiguous headings and the no-heading fallback root, hierarchy.py:370) or a
subsubsection get no title for that level; the full heading path, numbers and node type are never sent. Sections are never
merged (segmentation.py:400-410), so a one-line section is a 7-token passage (repro) whose only context is the neighbour.
Neighbours are picked by `document_sequence` (124-141) and may come from another chapter (they are labelled, so acceptable).

**B-14 (P2, scope, CONFIRMED)**
`chapter_scope` / `section_scope` / `outline` accept only chapter / section / subsection nodes
(passage_repository.py:18-19, 58-70, 165-172). Appendices, introduction, preface, parts and other_heading nodes cannot be
selected as an extraction scope (only via whole book/document).

**B-15 (P3, text quality, CONFIRMED by repro)** paragraphs.py:38-40 keeps the page-break hyphen: "infor-" + "mation" => "infor-mation".
Documented choice ("nothing is dropped") but it breaks verbatim quote matching and search.

**B-16 (P3, performance, CONFIRMED)** validation.py:388 filters all paragraphs for every node (O(nodes x paragraphs));
hierarchy.py:452-454 scans all markers per ambiguous candidate; detector.py:184 substring-tests every TOC entry against
every title. Fine for normal books, seconds for very large ones. Everything is in memory (all blocks: structure_repository.py:43-49).

**B-17 (P3, pages, CONFIRMED)** segmentation.py:324-325: pieces of a split single-block paragraph that spans pages all get
the whole paragraph's page range with status "exact" (repro: all 5 pieces show pages 1-3). ui/structure.py:320 labels node
pages "exact" whenever `page_start` is truthy.

**B-18 (P3, LLM, CONFIRMED)** llm.py: `LlmDecision.original_text` (84) is never compared with the candidate, so a model
that shifts ids misassigns silently; `parent_title` is stored (275) but never used for parenting; duplicate decisions for
one id: last wins; candidates beyond 60 get no LLM (187-196, INFO only). The classifier is a separate OpenAI-compatible
urllib client (99-148) with its own settings (config.py:69-75); it does not use the extraction model configuration.

**B-19 (P3, i18n, CONFIRMED)** Labels and keywords are English only (numbering.py:32-41, 209-227); roman/word numbers
English; title-case and lowercase-start heuristics assume Latin script. Non-English books rely on parser heading labels
and bbox height only.

**B-20 (P3, UI, CONFIRMED)** `_render_summary` etc. fine; passage settings form does not expose `chars_per_token`,
`tiktoken_encoding`, `table_split_factor` (taken from stored config, ui/structure.py:176-178).

### Not defects — enhancements
- E-1 Manual structure correction (rename/retype/merge/split/re-parent nodes, approve structure). Not found anywhere: both pages are view-only.
- E-2 Deterministic passage ids or a content hash + re-linking of knowledge after regeneration.
- E-3 Bound equation groups (cap by max tokens, keep "where ..." paragraph only).
- E-4 Recognise Definition/Theorem/Proof/Example/Remark starts as glue points; currently only ":"-terminated text before equation/table/list (segmentation.py:273-276), equation neighbours and captions are protected.
- E-5 Send the full heading path (and node type/number) with each passage.
- E-6 A real tokenizer for the configured extraction model.
- E-7 Footnote / code block kinds.

## 5. Semantic-risk mitigation summary (Q5)
Present: paragraph boundaries preferred; sentence-level split only for > max paragraphs; equation glued to preceding and
following paragraph; table + caption; figure caption with preceding content; "ends with ':'" glued to following
equation/table/list; 12% sentence overlap inside a node; one neighbour passage each side at extraction time.
Absent: any definition/term detection, "where/such that/if" condition tracking, cross-node context (a definition in
section 2.1 used in 2.2 relies on the single neighbour), overlap after a table/equation ending (overlap only from
`paragraph` kind, segmentation.py:38,369), overlap de-duplication downstream (B-04).

## 6. UI (Q8)
Structure page: document selector; "Detect structure" / "Detect structure again" (wired, service call, no confirm);
"Passage settings" (target/min/max/overlap %/tokenizer) + "Regenerate passages" (wired); metrics; expandable outline with
expand/collapse all; node detail (type, level, pages, confidence, issues, LLM reasoning); paragraphs and passages lists with
pagers and "include subsections"; "View passages of this section" navigation; Book details (stored vs detected metadata);
Warnings table with severity filter and low-confidence list. No edit / merge / split / approve controls exist.
Passages page: chapter and section pickers, include-subsections, paged list, open one passage with previous/next,
"Show in structure", provenance block (document, chapter, section, pages, ids, offsets, equation ids, bboxes). View only.
All controls found are wired to working service methods; no dead controls found.

## 7. Tests (Q9)
~221 test functions in the listed files. Strong: pure-function unit tests for segmentation rules (35), validation (33),
detection (33), LLM guardrails with a fake classifier and monkeypatched urllib (17), service round trips incl. idempotent
re-runs, rollback on failure, batching (27), context fitting (9), retrieval (10), one real sample book fixture (7).
Gaps: TOC immediately followed by a label heading (B-02); repeated back-matter keywords (B-03); long text/equation chains
(B-05); short-sentence overlap policy (B-06); non-ASCII sentence starts / CJK (B-07); footnotes between page-split
paragraphs (B-09); passage offset correctness (only paragraph offsets asserted, test_structure_paragraphs.py:121);
effect of re-detection/regeneration on knowledge units (B-01); overlap handling in the extraction prompt (B-04);
books with thousands of nodes (only a batching test); non-English headings. Tests need PostgreSQL for the service/UI parts
(not run in this audit).

## 8. Done well — do not change
- Pure, DB-free detection/segmentation pipeline with dataclass drafts; service only maps and persists.
- Single-transaction delete-and-insert under a row lock; previous structure kept on failure (structure_service.py:210-221).
- Conservation checks: every block in exactly one node/paragraph; paragraph text == source blocks; passage bodies == section text.
- Pages are never invented: exact / partial / unknown status carried from blocks to passages.
- LLM strictly advisory: ambiguous candidates only, cannot add headings or rewrite titles, failure-safe, off by default, key as SecretStr.
- `passage_paragraphs` link table with `is_overlap` and character ranges; bboxes, equation ids, figure/table refs on passages.
- Oversize passages are flagged, not silently truncated; target passage is never truncated at extraction time; context reduction is recorded.
- Segmentation config validated and stored with each run (`passage_config`), so results are explainable.
- Stale-structure detection via `source_run_id` (`is_outdated`).
