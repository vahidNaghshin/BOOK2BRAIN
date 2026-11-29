# Audit A — ingestion, parsing, equation extraction (Book2Brain)

Read-only audit. All files listed in the brief were read in full. Behaviour marked "probe" was reproduced
with a side-effect-free script (`a_probe.py`, same directory, run with `-B`; repo `git status` stayed clean).
Not run: pytest, Docling, Tesseract, DB, network. Anything depending on Docling/Tesseract/PyMuPDF runtime
behaviour is INFERRED.

Installed versions (from .venv dist-info): docling 2.148.0, docling-core 2.106.0, pymupdf 2.1, ebooklib 0.21,
lxml 6.1.3, pillow 13.0.0, bs4 4.15.0, pytesseract 0.3.13, latex2mathml 3.81.1, pylatexenc 2.11.

## 1. Per-file inventory

| File | Responsibility | Key classes / functions | Callers | Status |
|---|---|---|---|---|
| app/parsing/base.py | Parser template; turns exceptions into FAILED result | `Extraction`, `DocumentParser.parse/_extract`, `ProgressCallback` | all parsers; document_processing_service:272 | active |
| app/parsing/models.py | Intermediate representation (pydantic) | `BlockType`, `ExtractionStatus`, `ParseStage`, `ParsingIssue`, `ContentBlock`, `FormulaRegion`, `OcrSummary`, `ParsingResult` | everywhere in parsing | active |
| app/parsing/errors.py | Parser exception hierarchy | `ParserError` (+Corrupt/Encrypted/Unsupported/Empty/OcrUnavailable), `OcrPageError` | parsers | active |
| app/parsing/parser_factory.py | Format -> parser, wires OCR | `ParserFactory.get_parser` | document_processing_service:102, pipeline_service, job_runner, tools/evaluate_equations | active |
| app/parsing/pdf_parser.py | PDF: Docling text pass + per-page Tesseract fallback | `PdfParser`, `_render_page`, `_merge_page_ocr`, `_assemble` | factory | active |
| app/parsing/docx_parser.py | DOCX via Docling | `DocxParser` | factory | active |
| app/parsing/epub_parser.py | EPUB via ebooklib + BeautifulSoup(lxml HTML) | `EpubParser`, `_ItemExtractor`, `_tag_text`, `_flatten_toc` | factory; private helpers imported by equation_extractor.py:19-25 | active |
| app/parsing/docling_mapping.py | DoclingDocument -> ContentBlocks / FormulaRegions | `blocks_from_docling`, `formula_regions_from_docling`, `_looks_like_equation_box` | pdf_parser, docx_parser | active |
| app/parsing/docling_support.py | Cached Docling converters | `get_pdf_converter`, `get_formula_converter`, `get_docx_converter` | pdf/docx parser, pdf_equations | active |
| app/parsing/omml.py | Safe read of word/document.xml, OMML->LaTeX (Docling's converter), sanitised temp DOCX | `read_document_xml`, `omml_to_latex`, `readable_docx` | docx_parser, equation_extractor | active |
| app/parsing/ocr_service.py | Tesseract adapter | `OcrEngine`, `TesseractOcrEngine`, `_paragraphs_from_tesseract`, `OcrService` | factory, pdf_parser | active |
| app/parsing/scan_detection.py | Per-page OCR decision | `measure_text`, `decide_ocr` | pdf_parser | active |
| app/parsing/text_normalizer.py | Text cleanup | `normalize_text`, `join_wrapped_lines`, `normalize_blocks` | document_processing_service:283, ocr_service, parsing equation_service | active |
| app/parsing/equation/equation_models.py | Equation IR | `EquationBlock`, `EquationType`, `ValidationStatus`, `EquationExtractionStatus`, `ExtractionMethod`, reports | equation pkg, document_processing_service | active (`equation_category`, `EquationType.UNKNOWN`, `ValidationStatus.PENDING` never produced by the pipeline) |
| app/parsing/equation/equation_detector.py | `$..$`, `\(..\)`, `\[..\]` finder; EPUB img heuristics | `find_delimited_math`, `image_candidate` | equation_extractor | active |
| app/parsing/equation/math_symbols.py | Unicode -> LaTeX tables | `convert_text`, symbol dicts | mathml_converter | active |
| app/parsing/equation/latex_normalizer.py | Whitespace/delimiter tidy + equation-number guess | `normalize_latex` | parsing equation_service:190 | active |
| app/parsing/equation/equation_validator.py | Syntax plausibility + trust level | `validate_latex`, `text_layer_agrees` | parsing equation_service:201 | active |
| app/parsing/equation/mathml_converter.py | Presentation MathML -> LaTeX | `convert_mathml`, `_Converter` | equation_extractor | active |
| app/parsing/equation/equation_extractor.py | EPUB + DOCX equation extraction | `EpubEquationExtractor`, `DocxEquationExtractor`, `ExtractedEquations` | parsing equation_service | active |
| app/parsing/equation/pdf_equations.py | PDF equations: enrichment, math OCR, crops | `PdfEquationExtractor` | parsing equation_service | active |
| app/parsing/equation/equation_ocr.py | Math OCR adapters | `DoclingFormulaEngine`, `Pix2TextEngine`, `MathOcrService`, `build_math_ocr_service` | equation_service, pdf_equations, tools | active (pix2text optional, not installed) |
| app/parsing/equation/equation_service.py | Orchestrates extract -> normalise -> validate -> link | `EquationService` (#1), `EquationOutcome` | document_processing_service:103,520; tools/evaluate_equations | active |
| app/services/equation_service.py | Phase 2: bind model reading of an equation to stored Equation | `EquationService` (#2, same name), `classify_capture`, `related_expressions` | knowledge_service, knowledge_extraction_service | active; NAME COLLISION with the class above |
| app/services/file_validation.py | Upload validation | `sanitize_filename`, `format_from_filename`, `check_declared_mime_type`, `measure_stream`, `detect_format` | document_service | active |
| app/services/storage_service.py | Local storage with traversal guard | `LocalStorage`, `build_original_key`, `get_storage` | document_service, processing service, UI | active |
| app/services/document_service.py | Upload + delete | `DocumentService.upload/delete_document` | ui/upload.py, library UI | active |
| app/ui/equations.py | Equations page | `render_equations_page` | app shell | active |
| app/ui/upload.py | Upload form | `render_upload_page` | app shell | active |
| database/models/equation.py | `equations` table | `Equation` | repositories | active |
| database/models/extracted_block.py | `extracted_blocks` table | `ExtractedBlock` | repositories | active |
| database/models/document.py | `documents` table | `Document`, `ProcessingStatus` | everywhere | active |
| tools/compare_math_engines.py | Offline engine comparison on rendered formulas | `main` | manual CLI | active (dev tool) |
| tools/evaluate_equations.py | Offline end-to-end eval on synthetic PDF | `run`, `main` | manual CLI | active (dev tool) |
| tools/metrics.py | LaTeX canonical form + token similarity | `canonical`, `similarity` | both tools | active |
| ingestion/__init__.py | empty (0 bytes) | none | no imports anywhere | UNUSED (stale `__pycache__/upload.cpython-312.pyc` of a deleted module) |
| models/__init__.py | empty (0 bytes) | none | no imports anywhere | UNUSED |

## 2. Reconstructed flow

Upload
1. ui/upload.py:48-68 form (file + user-typed metadata). No metadata is read from the file.
2. document_service.py:69-78: `sanitize_filename` (basename, printable only, <=255) -> extension -> declared MIME vs extension ->
   `measure_stream` (sha256 + size cap, default 100 MB) -> `detect_format` (magic: `PK\x03\x04` + `mimetype`/`word/document.xml`, or `%PDF-` in first 1024 bytes) -> extension must equal detected format.
3. document_service.py:80-114: new UUID; stored name `<uuid>.<ext>`; key `original/<uuid>/<uuid>.<ext>`; duplicate check by sha256 (plus unique constraint + IntegrityError race handling 200-207); Document row; `storage.save` (temp `.part` in `storage/temporary`, fsync, rename; never overwrites); size re-check; commit. On any exception: rollback + delete stored file (115-122).
4. storage_service.py:43-49 rejects absolute keys, backslash, NUL, and anything resolving outside the root.

Text extraction (document_processing_service.py:268-288)
5. `ParserFactory.get_parser` -> `parser.parse` (base.py:51-96). ParserError -> FAILED result; any other exception -> FAILED with traceback in details.
6. PDF (pdf_parser.py:87-122): PyMuPDF open (corrupt / needs_pass / 0 pages checks 124-142); Docling converter with `do_ocr=False, do_table_structure=True` on the whole file (144-179); `blocks_from_docling` + `formula_regions_from_docling`; group by page; per-page `decide_ocr`; Tesseract on needy pages at `ocr_dpi` with formula regions whited out (257-265); OCR replaces the page's blocks only if it has more alnum chars and adequate confidence (294-337); assemble in page order.
7. DOCX (docx_parser.py:20-46): `readable_docx` replaces unconvertible OMML with plain text in a temp copy; Docling DOCX converter; `blocks_from_docling(with_pages=False)`.
8. EPUB (epub_parser.py:200-283): `ebooklib.read_epub`; spine order; each ITEM_DOCUMENT parsed with `BeautifulSoup(..., "lxml")`; noise tags and nav epub:types removed; block walker emits heading/paragraph/list/table/caption/other(pre).
9. `normalize_blocks` (text_normalizer.py:88-127): NFC, CRLF, invisible chars removed, unicode spaces -> space, ligatures expanded, control chars dropped, whitespace collapsed; original kept in `raw_text` when changed; empty blocks dropped; blocks renumbered.
10. Blocks persisted (document_processing_service.py:350-372) to `extracted_blocks` (text, raw_text, block_type, page_number, section_title, source_location JSONB, metadata JSONB). Summary (page_count, OCR summary, warnings, parser metadata) stored on the processing run. `formula_regions` are not persisted.

Equations (document_processing_service.py:505-536 -> app/parsing/equation/equation_service.py:75-135)
11. PDF: regions = Docling items labelled `formula` + small wide `picture` items as candidates (docling_mapping.py:47-80). Enrichment: a second Docling run with `do_formula_enrichment=True` on contiguous page ranges that contain formulas (pdf_equations.py:158-208), matched back by page + bbox within 3 pt (227-257). Unmatched regions -> math OCR on a 120 dpi crop (341-383). Picture candidates -> math OCR only, kept if output matches `[=^_<>]|\\[A-Za-z]+` (75-80, 302-320). PNG crop at `equation_crop_dpi` for every kept region (322-329).
12. EPUB: `<math>` -> TeX annotation if present else structural conversion; delimited LaTeX in text; `<img>` that looks like a formula -> alt-text LaTeX or math OCR on the image bytes (equation_extractor.py:118-163, 252-285; equation_service.py:139-183).
13. DOCX: every top-level `m:oMath` in `word/document.xml` via Docling's `oMath2Latex`; display iff parent is `m:oMathPara` (equation_extractor.py:313-345).
14. `_finalize` (equation_service.py:187-219): `normalize_latex`, equation number from `\tag{}` or trailing `(n)`, `validate_latex`, identity hash. `_link` (237-305): PDF by `docling_ref`, DOCX by block text == LaTeX, EPUB by unit text == block text; display equations get before/after block text (600 chars each) and `metadata.definitions_text` when the next block starts with "where/here/in which/with".
15. Crops saved to `equations/<document_id>/<random 8-hex token>/<sequence:05d>.png` (document_processing_service.py:560-576); `equations` rows replaced in one transaction; old crops deleted afterwards. UI (ui/equations.py) lists them with `st.latex` unless INVALID.

## 3. Answers to the nine questions

### Q1 Formats, extraction, IR, persistence
- PDF: Docling (layout + table structure, own OCR off) + PyMuPDF (open, page images, rendering) + pytesseract. Extracted: text, 1-based physical page, heading level (title = 0), tables flattened to `cell | cell` lines + rows/columns count, list items (enumerated, marker), captions, formula text, footnotes and code as OTHER with `docling_label`; bbox of first provenance only (+ `pages` list when multi-page), `coord_origin`, `docling_ref`, `element_index`. Reading order = Docling's `iterate_items()`. Page headers/footers excluded because they are outside Docling's body layer. Images/figures: not extracted (only captions). List nesting depth discarded (`_depth` unused, docling_mapping.py:94).
- DOCX: same mapping without pages. source_location = `docling_ref` + `element_index` only.
- EPUB: ebooklib + bs4. Headings h1-h6, p/dt/dd/summary, li (enumerated flag), table (flattened), pre (OTHER, preformatted), figcaption/caption; `epub_type` in metadata (footnote asides survive as paragraphs). source_location = spine_index, item_id, href, chapter_title (TOC title, else first heading), element_index, linear flag. Images, alt text, `<sup>/<sub>` semantics are lost.
- IR: `ContentBlock(text, block_type, page_number, section_title, source_location, sequence_number, metadata, raw_text)`; `ParsingResult(document_id, original_filename, file_format, extracted_at, extraction_method, page_count, blocks, warnings, errors, status, ocr, metadata, formula_regions, character_count)`; `FormulaRegion(page_number, bbox, docling_ref, original_text, candidate)`.
- `section_title` is the most recent heading of any level, not a hierarchy path.

### Q2 Upload path
Covered in flow 1-4. Strong points: content sniffing, extension/content agreement, sha256 duplicate detection with race handling, UUID storage names (user filename never touches the filesystem), atomic temp+rename, cleanup on failure, traversal guard with tests (tests/test_storage_service.py:84). Gaps: no decompressed-size / member-count check for ZIP containers; `detect_format` only catches `BadZipFile`; duplicates are global (the same file cannot belong to two books); no sweeper for orphans after a crash between save and commit; no metadata read from the file at upload (EPUB DC title/language are only put in the run summary at parse time).

### Q3 OCR / scan detection
Per page (scan_detection.py:43-60): garbled ratio > 0.3 (U+FFFD, private-use, control, unassigned) -> OCR; fewer than 25 alnum chars AND the page has images -> OCR; little text and no images -> blank, no OCR. Engine: Tesseract via pytesseract `image_to_data`, language `eng`, 300 dpi, 120 s/page timeout. Failure handling: page failure -> warning + PARTIAL; engine missing -> `OcrUnavailableError` (a ParserError) -> the whole document FAILS even when most pages are digital (pdf_parser.py:241, base.py:73-75); OCR disabled -> warning + PARTIAL. OCR never replaces better digital text. Docling's own OCR is off.

### Q4 Text normalisation
Safe overall (NFC not NFKC, ZWJ/ZWNJ kept, original retained in `raw_text`). It does not remove headers/footers and does not join hyphenated lines. Corruption risks sit elsewhere: OCR dehyphenation (probe: `well-`/`known` -> `wellknown`, `state-of-the-`/`art` -> `state-of-theart`), OCR pages keep running heads/page numbers as paragraphs, and EPUB flattening of sup/sub and of block children.

### Q5 Equations
- Detection: PDF = Docling layout label `formula` (display only) + picture heuristic (height <= 110 pt, aspect >= 1.5). EPUB = `<math>` elements (unprefixed only), delimiter regexes, img class/filename/alt hints. DOCX = `m:oMath`. No detection of inline maths in PDF, of HTML-markup maths in EPUB (`<i>E</i> = <i>mc</i><sup>2</sup>`), or of plain-text formulas anywhere.
- Engines: Docling formula enrichment (CodeFormula), Docling VLM engine applied to crops ("math OCR", no confidence), optional Pix2Text (confidence), Docling's `oMath2Latex`, in-house MathML converter.
- Normalisation: delimiters, whitespace, three superscript artefacts, `\tag` tidy. Does not rewrite maths.
- MathML: only MathML -> LaTeX (EPUB input). LaTeX -> MathML via latex2mathml is used solely as a renderability check inside the validator; the MathML is not stored.
- "Valid" means: non-empty, no blocklisted command, pylatexenc strict parse succeeds, `\left`/`\right` counts equal, does not end with an operator, latex2mathml converts without leaking commands; plus for model output either confidence >= 0.70 or every ASCII letter/digit of the PDF text layer occurs at least as often in the LaTeX. Syntax and provenance only; no semantic check, no comparison with the crop image, no dimensional or symbolic check.
- Levels: transcription = weakly checked (syntax + character-multiset containment, PDF with text layer only); interpretation = not checked at parse time (Phase 2 `classify_capture` records capture state, and its docstring says it does not judge the mathematics); explanation = not checked in this subsystem.
- Status enums: validation pending/valid/uncertain/invalid; run-level not_started/processing/completed/completed_with_warnings/failed/unavailable.
- Storage of images: `equations/<doc>/<token>/<NNNNN>.png`, token is a random uuid prefix per extraction, not a hash. PDF only; EPUB equation images are not copied to storage (only `image_src` recorded).
- Links: `page_number` (PDF only), `extracted_block_id` (FK, SET NULL), `metadata.block_sequence`, `section_title`, `surrounding_text`, `source_location`, `bounding_box`, `crop_reference`.
- Variable definitions: not parsed. Only a verbatim copy of the following block in `metadata.definitions_text` when it starts with an opener word. No symbols, units or meanings are extracted.
- Numbering: `\tag{}`; trailing `(n)` in LaTeX; EPUB/DOCX paragraph whose remaining text is exactly `(n)`. PDF numbers are normally outside Docling's formula box, so they are mostly missed.
- Inline vs display: EPUB (display attr / `$$` / stands alone) and DOCX (oMathPara) distinguish; PDF is always DISPLAY.

### Q6 Page fidelity
PDF `page_number` is the 1-based physical index from Docling provenance. Printed page labels are never read (no `get_label`/page-label code found by grep). EPUB and DOCX store NULL; EPUB `page-list` nav is deleted and `epub:type="pagebreak"` markers are ignored; DOCX has no paragraph index on blocks (equations use `paragraph_index` of document.xml, blocks use Docling refs - two unrelated coordinate systems).

### Q8 Dead / duplicated
- `ingestion/`, `models/` empty and unimported.
- Two classes named `EquationService` (app/parsing/equation/equation_service.py:62, app/services/equation_service.py:143).
- Duplicated: noise/nav stripping (epub_parser.py:71-76 vs equation_extractor.py:124-129); bbox origin flip (pdf_parser.py:42-45, pdf_equations.py:335-337, 399-402); invisible/space tables (text_normalizer.py:24-25 vs latex_normalizer.py:26-30); `_ENDS_WITH_CONTROL_WORD` (math_symbols.py:5, mathml_converter.py:22); `_MAX_SECTION_TITLE` (docling_mapping.py:7, epub_parser.py:25); `_NUMBER_ONLY` vs `_TRAILING_NUMBER`.
- equation_extractor imports five private names from epub_parser (19-25); alias block at 306-307 adds nothing.
- Redundant condition pdf_parser.py:227; `_equation_for` annotated `-> EquationBlock` but returns None for rejected candidates (pdf_equations.py:268, 313).
- Every document is read repeatedly: EPUB twice (parser + equation extractor), PDF by PyMuPDF twice and by Docling twice (text pass + enrichment ranges).

### Q9 Tests
- Meaningful: PDF parser against real Docling on generated PDFs (structure, pages, bbox, mixed scanned), OCR merge policy with a fake engine, error paths (corrupt, encrypted, zero pages, truncated), EPUB walker behaviours, DOCX order/tables/lists, storage traversal keys, upload rollback and duplicate paths, normaliser idempotence, validator happy/invalid cases, enum/DB-constraint parity.
- Mocked away: Tesseract (FakeOcrEngine; one real test behind the `ocr` marker), formula enrichment and math OCR (FakeFormulaConverter / FakeMathEngine; one real-model test that skips offline and asserts a single equation `E=mc^{2}`).
- Gaps: no test for trailing-comma equations, `f(2)` numbering, `%`/`&` from MathML, prefixed MathML, `<sup>/<sub>`, block children inside li/td/dd, transparent PNG equation images, oversized images, zip bombs, printed page labels, rotated pages, multi-column order, hyphenated compounds at line breaks, short-`have` matching in Phase 2, large documents. Fixtures are all synthetic; no real-book ground truth. tools/ are not exercised beyond test_day5_tools (2 tests).

## 4. Findings

Priority: P0 data loss/security now, P1 wrong knowledge stored silently, P2 robustness/limited-scope correctness, P3 minor.

| ID | Pri | Category | Status | Where | What | Why it matters |
|---|---|---|---|---|---|---|
| A-01 | P1 | Text corruption (EPUB) | CONFIRMED (probe) | app/parsing/epub_parser.py:28-38 | `_text_parts` flattens `<sup>`/`<sub>`: `mc<sup>2</sup>` -> `mc2`, `10<sup>6</sup>` -> `106`, `H<sub>2</sub>O` -> `H2O`, footnote marker -> `note1` | Exponents, indices and powers of ten become different numbers in the text fed to the LLM, with no warning |
| A-02 | P1 | Text corruption (EPUB) | CONFIRMED (probe) | app/parsing/epub_parser.py:18, 28-38 | `<math>` is not treated specially by the text parser; its token text and its TeX annotation are both concatenated into the paragraph (`We have x2x^2 here.`) | Garbled maths in every MathML paragraph of the stored text; the clean LaTeX exists only in `equations` |
| A-03 | P1 | Equation validation | CONFIRMED (probe) | app/parsing/equation/equation_validator.py:39-42, 108-109 | `_DANGLING_END` includes `,`: `E = mc^{2},` is INVALID | Display equations very often end with a comma; they are marked invalid, not rendered in the UI (ui/equations.py:241-244) and downgraded in Phase 2 (services/equation_service.py:84-85) |
| A-04 | P1 | Equation numbering | CONFIRMED (probe) | app/parsing/equation/latex_normalizer.py:35, 130-131; equation/equation_service.py:196-199 | `_TRAILING_NUMBER` treats any trailing parenthesised number as an equation number: `y = f(2)` -> number `2`, type NUMBERED; `g(10)` -> `10` | False equation numbers and types; cross-references by number resolve to the wrong equation |
| A-05 | P1 | Equation detection (EPUB) | CONFIRMED (probe) | app/parsing/equation/equation_extractor.py:144; mathml_converter.py:85 | Only unprefixed `<math>` is found. With `m:math` / `mml:math` the lxml HTML parser yields tags named `m:math`, so zero equations are detected and the element text leaks into prose | Whole books using prefixed MathML produce no equations and report success |
| A-06 | P1 | Equation correctness | CONFIRMED (probe) | app/parsing/equation/mathml_converter.py:100-107, 208-213 | `<mo>%</mo>` and `&amp;` are emitted raw: `50%+3` (everything after `%` is a LaTeX comment) and `a&b` both validate as VALID with the "authoritative" method; `mlabeledtr` label becomes a matrix cell | Truncated or malformed LaTeX stored as valid and trusted |
| A-07 | P1 | Validation semantics | CONFIRMED (probe) | app/parsing/equation/equation_validator.py:69-78, 127-141 | `text_layer_agrees` counts ASCII letters/digits including those inside command names: `x = \frac{7}{9}` agrees with text `a c`; Greek and operators are ignored (`\alpha+\beta` vs `α + γ` agrees). MATH_OCR with confidence 0.71 is VALID | "valid" for model-recognised PDF equations is close to "parses"; wrong transcriptions pass |
| A-08 | P1 | Silent data loss (PDF OCR pages) | CONFIRMED (read) | app/parsing/docling_mapping.py:133-134; pdf_parser.py:257-261, 282; equation/equation_service.py:266-271 | On OCR pages formula regions are whited out before Tesseract, and formula items with empty text create no block. The equation then has no `extracted_block_id`, no section title and no surrounding text; if recognition fails the content exists only as an INVALID row and a crop. Masking is applied whenever `equation_extraction_enabled`, even with math OCR disabled | Scanned books lose the link between equations and prose; equation content can vanish from the text stream |
| A-09 | P1 | Phase 2 binding | CONFIRMED (read) | app/services/equation_service.py:166-171 | Minimum length 3 is enforced on the model's string only; a stored equation whose compact form is one character (`x`, `n`, `2`) satisfies `have in w` for almost any reading, and the first candidate wins | Model readings are bound to the wrong stored equation (wrong source LaTeX, crop, location) |
| A-10 | P2 | Security: decompression | CONFIRMED absent (read) | app/services/file_validation.py:106-129; app/parsing/epub_parser.py:208; omml.py:16, 30-36, 99-106 | No uncompressed-size or member-count limit for EPUB/DOCX. ebooklib and Docling load every member; only our own read of `word/document.xml` is capped, at 200 MB, then parsed into an lxml tree | A 100 MB upload can expand to many GB and kill the Streamlit process (single-process app) |
| A-11 | P2 | Robustness: images | CONFIRMED (read + probe of PIL types) | app/parsing/equation/equation_service.py:166-173, 111-122 | Only `MathOcrError`/`OSError` are caught around `Image.open(...).convert`. `DecompressionBombError` (subclass of Exception), `ValueError`, `SyntaxError` escape to the outer handler and mark the whole document's equation extraction FAILED, discarding all already-extracted MathML/LaTeX equations | One bad image in an EPUB loses every equation of the book |
| A-12 | P2 | Recognition quality | CONFIRMED (probe of PIL) | app/parsing/equation/equation_service.py:167 | `.convert("RGB")` on a transparent PNG drops alpha: transparent pixels become black, so black glyphs on transparency become an all-black image | Typical EPUB equation images are transparent PNG/GIF; math OCR gets a black rectangle |
| A-13 | P2 | Availability | CONFIRMED (read) | app/parsing/pdf_parser.py:240-241; base.py:73-75 | Missing Tesseract or language pack raises `OcrUnavailableError`, a ParserError, so the entire PDF fails even if one page out of hundreds needed OCR | A mostly digital book cannot be ingested until OCR is installed or disabled globally |
| A-14 | P2 | Text corruption (OCR) | CONFIRMED (probe) | app/parsing/text_normalizer.py:75-82 | Dehyphenation joins any `letter-` + lowercase start: `well-`/`known` -> `wellknown`; the docstring says compounds are left alone | Real hyphenated compounds are altered on OCR pages (default on) |
| A-15 | P2 | Text corruption (EPUB) | CONFIRMED (probe) | app/parsing/epub_parser.py:131-132, 148-152, 162 | Block children inside `li`, `td`, `dd` are concatenated with no separator: `First para.Second para.`, `AB \| C` | Words glued across paragraphs; table cells merged |
| A-16 | P2 | False positives | CONFIRMED (read + probe) | app/parsing/docling_mapping.py:37-44, 63; pdf_equations.py:75-80, 311 | Any small wide picture is sent to math OCR and kept if the output contains one LaTeX command or one of `=^_<>` (`\text{Company Logo}` passes) | Logos, banners and figure strips become equations (UNCERTAIN at best, VALID if a text layer happens to agree) |
| A-17 | P2 | False positives (EPUB) | CONFIRMED (probe) | app/parsing/equation/equation_detector.py:18, 52-54 | `it costs $5, i.e., 5$ per unit` -> equation `5, i.e., 5`; `(was $7)$` -> `7)`. Method LATEX_DELIMITERS is authoritative, so these can be VALID | Prose stored as trusted equations |
| A-18 | P2 | Page fidelity | CONFIRMED absent (grep) | app/parsing/docling_mapping.py:26-27; database/models/extracted_block.py:44; equation.py:66 | Only the physical PDF index is stored; printed page labels are never captured; EPUB page-list/pagebreak markers are discarded (epub_parser.py:19) | Citations cannot be given in the book's own page numbers; front-matter offsets make every page number differ from the printed one |
| A-19 | P2 | Coverage | CONFIRMED (read) | app/parsing/equation/pdf_equations.py:281; docling_mapping.py:55-56 | PDF equations are always DISPLAY; inline maths in PDFs is never extracted. Equation numbers are found only if the model emits `\tag` or a trailing `(n)` | Inline definitions and most PDF equation numbers are missing |
| A-20 | P2 | Coverage | CONFIRMED (read) | app/parsing/equation/equation_service.py:50, 291-305 | Variable definitions are not captured as data; only the next block verbatim, and only when it starts with `where/here/in which/with` (`with ` also matches ordinary sentences) | No symbol table, units or meanings; anything downstream must re-derive them |
| A-21 | P2 | Linking | INFERRED | app/parsing/equation/equation_service.py:272-278, 279-288; equation_extractor.py:418 | DOCX link requires block text == our LaTeX exactly (the block text has been whitespace-normalised, the hint has not); inline DOCX equations never link; EPUB link takes the first block with identical text in the chapter | Missing or wrong `extracted_block_id` and context |
| A-22 | P2 | Memory | INFERRED | app/parsing/pdf_parser.py:154; pdf_equations.py:55, 329; equation_extractor.py:62, 280; pdf_parser.py:35-36 | Whole-document Docling conversion, all crops and all EPUB images held in memory at once; page render at 300 dpi has no pixel cap | Large or image-heavy books can exhaust memory |
| A-23 | P2 | Evaluation validity | CONFIRMED (read) | tools/evaluate_equations.py:59-64; tests/factories.py:289 | Each truth is paired with its most similar prediction without one-to-one assignment; no false-positive metric; corpus is synthetic matplotlib renderings only | Reported accuracy is optimistic and says nothing about real books |
| A-24 | P3 | Normaliser edge | CONFIRMED (probe) | app/parsing/equation/latex_normalizer.py:88 | ` *([\^_]) *` removes the space of a control space: `x\ ^{2}` -> `x\^{2}`; `a \_ b` -> `a \_b` | Rare change of meaning despite the "never changes meaning" contract |
| A-25 | P3 | UI | CONFIRMED (read) | app/ui/equations.py:27; equation_models.py:44 | Label key `docling_enrichment` never matches the stored value `docling_formula_enrichment` | Raw enum value shown |
| A-26 | P3 | Upload errors | CONFIRMED (read) | app/services/file_validation.py:112-123; document_service.py:73 | Only `BadZipFile` is caught; `RuntimeError` (encrypted member), `NotImplementedError`, `zlib.error` surface as "unexpected error" | Poor message, not a data risk |
| A-27 | P3 | Orphans | INFERRED | app/services/document_service.py:108-114; storage_service.py:53-71 | A crash between `save` and `commit` leaves a stored file with no row; `.part` files in `temporary/` are never swept | Slow storage leak |
| A-28 | P3 | Information exposure | CONFIRMED (read) | app/parsing/base.py:78-83 | Full traceback (absolute paths) stored in `ParsingIssue.details` | Internal paths in DB / UI |
| A-29 | P3 | Maintainability | CONFIRMED (read) | app/parsing/equation/equation_service.py:62; app/services/equation_service.py:143 | Two unrelated classes named `EquationService` | Easy to import the wrong one |
| A-30 | P3 | Dead code | CONFIRMED (grep) | ingestion/__init__.py; models/__init__.py | Empty packages, no importers; stale pyc for a deleted `ingestion/upload.py` | Confusing layout |
| A-31 | P3 | Tools | CONFIRMED (read) | tools/compare_math_engines.py:6 vs 36; tools/evaluate_equations.py:27, 41, 46 | Docstring says 300 dpi, code uses 150; tools import from `tests.factories`; two `mkdtemp` directories per scenario never removed | Minor inaccuracies and temp leak |
| A-32 | P3 | OCR content | CONFIRMED (read) | app/parsing/pdf_parser.py:339-356 | OCR pages emit every Tesseract paragraph as PARAGRAPH, including running heads and page numbers; structure (headings, tables) is lost on those pages | Noise in scanned books |
| A-33 | P3 | DOCX coverage | INFERRED | app/parsing/omml.py:31-34; equation_extractor.py:321, 304 | Only `word/document.xml` (no footnotes/endnotes); heading detection by English style ids; nested paragraphs (text boxes) can yield the same oMath twice | Missed or duplicated equations in some documents |
| A-34 | UNKNOWN | Coordinates | UNKNOWN | app/parsing/pdf_parser.py:38-48; pdf_equations.py:397-405 | Bbox maths assumes Docling page coordinates equal PyMuPDF `page.rect` (no handling of rotation or crop-box offset) | Crops and OCR masks could be misplaced on rotated/cropped pages; not verified |

Optional enhancements (not defects): store printed page labels; persist `formula_regions` so re-extraction need not re-parse; write recognised LaTeX back into EQUATION blocks; keep table structure (Docling can export markdown/HTML); extract figures; hierarchical section path; one-to-one assignment and precision in the eval tool.

## 5. Done well - keep

- Upload validation order, content sniffing, sha256 dedupe with race handling, UUID storage names, atomic write, cleanup on failure (document_service.py:69-122; storage_service.py:43-83).
- XML hardening in omml.py:35 (`resolve_entities=False, no_network=True, huge_tree=False`); ebooklib 0.21 also parses with `resolve_entities=False`.
- Parsers never raise for document problems; per-chapter and per-page isolation; PARTIAL status.
- Page numbers are never invented for EPUB/DOCX.
- OCR is page-level, never replaces better digital text, and records confidence and reasons.
- `raw_text` kept beside normalised text; NFC rather than NFKC.
- Equation provenance: `original_latex`, original MathML/OMML, method, engine-reported confidence only, crops for every PDF region, failed regions recorded as INVALID rather than dropped or invented.
- Unsafe-command blocklist before rendering; INVALID LaTeX is not rendered.
- Equation extraction isolated from text extraction; crop replacement is ordered so a failure leaves the previous set intact.
- Malformed OMML no longer destroys DOCX text, and the original file is never modified.
