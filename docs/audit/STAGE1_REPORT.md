# Book2Brain (Book2AI) — Stage 1: Reverse-Engineering and Implementation Audit

Date: 2026-11-29 · Commit audited: `0f4ff7c` (branch `main`, clean tree) · App version `0.1.0`

**How to read this report**

- Finding IDs (`A-01`, `C-03`, …) are stable. The letter is the subsystem: A parsing/equations, B structure/chunking, C LLM extraction, D database, E UI/pipeline/security, F tests/evaluation, G cross-cutting. Full per-file detail and every finding's line references are in [`appendix/`](appendix/).
- Evidence labels: **CONFIRMED** = read in the cited lines; **CONFIRMED (repro)** = additionally reproduced by running the pure function on a toy input; **INFERRED** = follows from several code facts but not directly observed; **UNKNOWN** = could not be established.
- No project file was modified. The only files added are under `docs/audit/`.
- What was executed: the full test suite (offline, against the dedicated `_test` database), read-only `SELECT`s against the application database, and side-effect-free probes of pure functions. No LLM, no network, no migrations, no Streamlit session.

---

## 1. Executive Summary

**Purpose.** Book2Brain ingests a book (PDF, EPUB, DOCX), turns it into normalised text blocks, detects its chapter/section structure, cuts it into LLM-sized passages, and asks an LLM to extract typed *knowledge units* (concept, principle, method, framework, evidence, example, equation) and typed relationships between them. Every unit is tied back to source passages with a quote, pages and a verification status. A person can browse, filter, re-verify, and approve/reject units.

**What exists.** A single-process Streamlit application (8 screens) over PostgreSQL (22 tables, 10 linear migrations), with two in-process background job runners, four LLM provider families (Ollama, OpenAI-compatible, Anthropic, AWS Bedrock), a lexical evaluation harness and 8 CLI tools. There is **no HTTP API**, **no authentication**, **no embeddings/vector search** (pgvector is installed but no column uses it) and **no export**.

**Overall quality.** Above average for a project of this age. The code is layered (UI → services → repositories → models), consistently typed, densely constrained at the database level, and unusually honest about provenance: model-config snapshots on every attempt, raw responses kept, source text never overwritten by model output, page numbers never invented. The test suite is large and green: **1444 passed, 7 skipped, 0 failed** in 122 s (my run).

**The main problems are at the seams between subsystems, not inside them.**

| # | Finding | Priority |
|---|---|---|
| 1 | Re-running "Detect structure" or "Regenerate passages" deletes all passages and, by cascade, every knowledge unit's evidence link (quote, offsets, verification). One click, no confirmation, no warning that knowledge is affected. Identity of units, dedup and "already extracted" tracking are all keyed on passage UUIDs that are regenerated randomly, so the next extraction duplicates the whole book. (B-01, D-01, C-04, E-03) | **P0** |
| 2 | "Valid" / "verified" overstate what was checked. A unit with no quote is `valid` and its source `verified`; a one-word quote passes; unit content is never compared with the passage. (C-03) | P1 |
| 3 | Human verification is a status field, not a workflow: no editing, no reviewer identity, no history, the note is overwritten, approval is allowed on units with invalid sources. All 456 units in the working database are `unreviewed`. (D-02, E-10, D-08) | P1 |
| 4 | Same-passage dedup ignores the title and uses word-set overlap, so `F = m a` and `a = F / m` are "duplicates" and the second is silently dropped. (C-02) | P1 |
| 5 | A blank or over-long quote from the model raises an uncaught exception that discards the attempt record, raw response and token usage of a paid call. (C-01) | P1 |
| 6 | EPUB text is corrupted before the LLM sees it: superscripts/subscripts are flattened (`10⁶` → `106`, `mc²` → `mc2`) and MathML is concatenated into prose. (A-01, A-02) | P1 |
| 7 | The published evaluation numbers are not reliable: ground truth is AI-drafted and unreviewed, n = 17 units, matching is substring-based, and three metrics are biased upward by construction. (F-01, F-03–F-08) | P1 |
| 8 | No authentication; Postgres published on all interfaces. Acceptable only for single-user localhost use. (E-01, E-14) | P1 (deployment-dependent) |
| 9 | Processing screen: the document selector cannot be changed (state is overwritten before the widget is built). (E-02) | P1 |
| 10 | In-process job runners: a restart orphans running jobs; a cancelled-while-queued extraction still runs and spends model calls. (E-06, E-07, C-06) | P2 |

**Highest-priority improvements** (detail in [`STAGE2_ROADMAP.md`](STAGE2_ROADMAP.md)): (1) guard and then fix passage regeneration so evidence survives; (2) make the validity vocabulary truthful and require evidence; (3) add a real review record (who, when, what changed, original preserved); (4) fix the dedup and parsing defects; (5) repair the evaluation harness before quoting any quality number.

---

## 2. Project Structure and Inventory

### 2.1 Technology (discovered, not assumed)

| Concern | Actual |
|---|---|
| Language / runtime | Python 3.12 (`.venv`), 226 `.py` files, ≈ 60 k lines incl. tests |
| UI | Streamlit (only interface) — `app/main.py` |
| Database | PostgreSQL 16 (`pgvector/pgvector:pg16` via `docker-compose.yml`), SQLAlchemy 2 ORM, psycopg 3, Alembic |
| Parsing | Docling (PDF, DOCX), PyMuPDF (PDF checks, rendering), ebooklib + BeautifulSoup/lxml (EPUB), Tesseract via pytesseract (OCR), pylatexenc + latex2mathml (equation validation) |
| LLM | Own thin adapters over `urllib` (OpenAI-compatible, Anthropic) and `boto3` (Bedrock Converse). No LangChain or SDK wrappers |
| Config | pydantic-settings from `.env` (`app/config.py`), model definitions in `config/llm_models.json` |
| Background work | Two `ThreadPoolExecutor(max_workers=1)` inside the Streamlit process |
| Tests | pytest, 67 test files, Streamlit `AppTest` for screens |
| Not present | HTTP API, auth, task queue/broker, embeddings, vector search, export, CI config, Dockerfile for the app, dependency lock file |

### 2.2 Directory structure and classification

| Path | Files | Category | Responsibility | Status |
|---|---|---|---|---|
| `app/main.py` | 1 | Entry point | Streamlit page config, header, screen dispatch | Active |
| `app/config.py`, `app/logging_config.py` | 2 | Configuration | `Settings` (env + `.env`), logging | Active |
| `app/schemas.py` | 1 | DTOs | Pydantic read models passed to the UI | Active |
| `app/ui/` | 11 | Frontend | One module per screen + `navigation`, `selection`, `formatting` | Active |
| `app/services/` | 20 | Application services | Orchestration, transactions, job runners | Active |
| `app/repositories/` | 9 | Data access | Queries and bulk replace per aggregate | Active |
| `app/parsing/` | 14 | Document processing | Parsers, Docling mapping, OCR, scan detection, normalisation | Active |
| `app/parsing/equation/` | 10 | Equation extraction (Phase 1) | Detection, MathML/OMML→LaTeX, normalise, validate, math OCR | Active |
| `app/structure/` | 14 | Structure & chunking | TOC, headings, hierarchy, paragraphs, segmentation, validation, optional LLM | Active |
| `app/extraction/` | 16 | LLM integration | Providers, model config, prompts, parsing, validation, single-call service | Active |
| `app/knowledge/` | 6 | Domain model | Typed content schemas, fingerprint, relationship rules | Active |
| `app/evaluation/` | 5 | Evaluation | Dataset format, lexical metrics, runner, report | Active (tool-only) |
| `database/models/` | 8 | Persistence | ORM models | Active |
| `database/migrations/` | 10 revisions | Persistence | Alembic, single linear head `6a1c3d9e7f20` | Active |
| `database/connection.py` | 1 | Persistence | Engine, session scope, connection check | Active |
| `tools/` | 7 | CLI utilities | Extraction CLI, evaluation, benchmark, migration check, equation eval | Active |
| `tests/` | 67 + 8 helpers | Testing | See §16 | Active |
| `config/llm_models.json` | 1 | Configuration | 3 static model definitions (Bedrock models are discovered at runtime) | Active |
| `docs/phase2/` | 5 | Documentation | Completion, evaluation, performance reports | Partly stale (§15) |
| `evaluation/` | 4 | Evaluation data | 2 draft datasets, 1 stored result | Active |
| `ingestion/`, `models/` | 2 | Legacy | Empty `__init__.py`, zero importers (grep) | **Dead** (A-30) |
| `storage/equations/**` | 435 PNG | Runtime data | Equation crops of real uploaded books, tracked in git although `.gitignore` excludes the folder | **Should not be tracked** (F-22) |
| `Book2Brain.code-workspace` | 1 | Editor config | References an unrelated local folder | Hygiene (E-23) |

Per-file inventories (responsibility, key classes/functions, callers, status) are in the appendices: parsing/equations [A](appendix/A_parsing_equations.md), structure [B](appendix/B_structure_segmentation.md), extraction [C](appendix/C_llm_extraction.md), database/repositories [D](appendix/D_database.md), UI/pipeline [E](appendix/E_ui_pipeline_security.md), tests/tools [F](appendix/F_tests_evaluation.md).

### 2.3 Entry points

| How | Command | What it starts |
|---|---|---|
| Application | `streamlit run app/main.py` | UI + both job runners (lazily, via `st.cache_resource`) |
| Database | `docker compose up -d` | Postgres + pgvector only |
| Schema | `alembic upgrade head` | Migrations (URL from settings, not `alembic.ini`) |
| Connection check | `python -m database.connection` | Prints connected / not connected |
| Model check | `python -m app.extraction.check` | Validates model config / connectivity |
| Extraction CLI | `python -m tools.extract_knowledge` | Synchronous run; `--dry-run` stores nothing |
| Evaluation | `python -m tools.evaluate_extraction`, `tools.benchmark_extraction`, `tools.evaluate_equations`, `tools.compare_math_engines` | Offline evaluation / benchmarks |
| Migration safety | `python -m tools.check_migrations_on_copy` | Runs migrations on a copy of the database |
| Tests | `pytest` | Uses `<db>_test` (created on demand) |

There is no dependency injection: screens construct services inline per interaction with a fresh `session_scope()`; configuration is a process-wide `lru_cache`d `Settings`.

---

## 3. Functional Requirements and Feature Inventory

Requirements were reconstructed from the README (713 lines, the closest thing to a specification), the UI, the schema and the tests.

### Table A — Feature implementation assessment

Status vocabulary per the brief: VERIFIED = independently exercised (my test run and/or probe) and behaves as intended; PARTIALLY VERIFIED; FAILED = a defect was established; NOT IMPLEMENTED.

| Feature | Expected functionality | Actual implementation | Status | Evidence |
|---|---|---|---|---|
| Upload & register | Validate, dedupe, store file, create book/document | Extension + MIME + magic-byte check, sha256 dedupe with race handling, atomic write, rollback | VERIFIED | `document_service.py:69-122`; `test_upload_service.py` (pass) |
| Metadata extraction | Title/author from file | User-typed only; optional detection can fill *empty* fields, off by default | PARTIALLY VERIFIED | `upload.py:48-68`; `config.py:65` |
| PDF parsing | Text, pages, headings, tables, bbox | Docling + PyMuPDF; tables flattened; figures not extracted; physical page index only | VERIFIED (synthetic PDFs) | `pdf_parser.py:87-122`; A-18 |
| OCR for scans | Detect and OCR scanned pages | Tesseract per page, digital text kept when better; missing Tesseract fails whole PDF | PARTIALLY VERIFIED | `scan_detection.py:43-60`; A-13 |
| EPUB parsing | Faithful text | Works, but sup/sub flattened and MathML concatenated into prose | **FAILED** (fidelity) | A-01, A-02 (repro) |
| DOCX parsing | Text + equations | Docling on a sanitised temp copy; no footnotes | PARTIALLY VERIFIED | `docx_parser.py:20-46`; A-33 |
| 12-stage pipeline, resume | Stage tracking, resume after failure | Implemented; row-locked; resumable stages | VERIFIED | `pipeline_service.py`; `test_pipeline.py`, `test_resumable_processing.py` |
| Structure detection | Chapter/section tree | Additive heading scoring + TOC + numbering; optional LLM for ambiguous headings | PARTIALLY VERIFIED | B-02, B-03 (repro) are real mis-detections |
| Passage segmentation | Bounded, section-aware chunks with overlap | 500/750/1000 tokens, 12 % overlap, never crosses nodes | PARTIALLY VERIFIED | B-05 (2× max passage), B-07 (non-English) |
| Phase 1 equation extraction | Find equations, LaTeX, validate, crop | Implemented for PDF/EPUB/DOCX | PARTIALLY VERIFIED | A-03…A-07 (repro) |
| Knowledge extraction | Typed units with evidence | Implemented end to end, 7 categories × passage | VERIFIED (scripted model); live quality NOT VERIFIED | `test_knowledge_extraction_pipeline.py`; §10 |
| Structural validation | Reject malformed output, correct, retry | Implemented, all-or-nothing, correction turn | VERIFIED, one hole | C-01 (repro) |
| Source validation | Passage ids/pages must exist | Hard errors → correction | VERIFIED | `validation.py:54-159` |
| Semantic validation | Evidence supports the claim | Quote-substring check only, as a warning; quote optional | **FAILED** against the stated goal | C-03 (repro) |
| Deduplication | No duplicate units | Exact fingerprint + same-passage Jaccard; cross-passage none | **FAILED** (false positives) / PARTIAL | C-02 (repro), C-15 |
| Relationship extraction | Typed edges with evidence | Separate LLM pass, endpoint/type rules, unique edge | PARTIALLY VERIFIED | C-11 |
| Execution provenance | Model, prompt, params, attempts, tokens | Snapshots on run/execution/attempt; no prompt hash; cost always NULL | PARTIALLY VERIFIED | C-14, C-18, G-01 |
| Knowledge browser | List, filter, search | Filters + `ILIKE` search + pager | VERIFIED | `test_knowledge_ui.py` |
| Re-verify sources | Re-check quotes against passages | "Verify sources" button, auto-resolves flags | VERIFIED | `test_day4_ui.py` |
| Review: approve / reject | Record a decision | Status + overwritable note + timestamp | VERIFIED as built | `knowledge_repository.py:127-135` |
| Review: edit / approve-with-changes | Correct a unit, keep the original | Absent | NOT IMPLEMENTED | grep: no code path mutates `title`/`content`/`details` |
| Review: history, reviewer identity | Audit trail | Absent | NOT IMPLEMENTED | D-02 |
| Quality dashboard | Reliable quality metrics | Counts expander on Knowledge screen; per-book figures on a per-document screen | PARTIALLY VERIFIED | E-13 |
| Evaluation harness | Measure extraction quality | Lexical matching, biased metrics, draft datasets | **FAILED** (validity) | F-01…F-08 |
| Model switching by config | No code change needed | True for the 4 provider families | VERIFIED (config level) | `model_config.py`, `settings.py:58-66` |
| Embeddings / vector search | — | Extension installed, unused | NOT IMPLEMENTED | 0 `vector` columns (queried) |
| Export | — | Absent | NOT IMPLEMENTED | E §6 |
| HTTP API, auth, multi-user | — | Absent | NOT IMPLEMENTED | E-01 |

---

## 4. Overall Software Architecture

A layered monolith. Boundaries are mostly respected; the exceptions are listed in §18.

```mermaid
flowchart TB
  subgraph FE["Frontend — Streamlit (app/ui, app/main.py)"]
    LIB[Library] --- UPL[Upload] --- STR[Structure] --- PAS[Passages]
    PRO[Processing] --- EQU[Equations] --- EXT[Extraction] --- KNO[Knowledge]
  end
  subgraph BG["Background (same process)"]
    PJR["ProcessingJobRunner<br/>1 thread"]
    EJR["ExtractionJobRunner<br/>1 thread"]
  end
  subgraph SVC["Application services (app/services)"]
    DS[DocumentService] --> PS[PipelineService] --> DPS[DocumentProcessingService]
    PS --> SS[StructureService]
    KES[KnowledgeExtractionService] --> CP[ContextPreparer]
    KES --> RE[RelationshipExtraction]
    KES --> PV[ProvenanceService] --> RFS[ReviewFlagService]
    KS[KnowledgeService]
    EQS["EquationService (Phase 2 binding)"]
  end
  subgraph DOM["Domain / pure logic"]
    PAR["app/parsing<br/>parsers, OCR, normaliser"]
    PEQ["app/parsing/equation"]
    STU["app/structure<br/>headings, hierarchy, segmentation"]
    EXS["app/extraction<br/>prompts, parsing, validation, service"]
    KNW["app/knowledge<br/>schemas, fingerprint, rules"]
  end
  subgraph LLM["LLM adapters (app/extraction/providers.py, bedrock.py)"]
    OAI[OpenAI-compatible / Ollama] --- ANT[Anthropic] --- BED[Bedrock Converse]
  end
  subgraph DATA["Persistence"]
    REPO[app/repositories] --> ORM[database/models] --> PG[(PostgreSQL 16)]
    FS[("Local storage/<br/>original, equations")]
  end
  FE --> SVC
  FE --> BG --> SVC
  SVC --> DOM
  SVC --> REPO
  DS --> FS
  EXS --> LLM
  STU -. "optional, off by default" .-> OAI
  LLM --> EXTSVC[("External model endpoints")]
```

**State ownership.** PostgreSQL is the single source of truth, including job progress. Files live under `storage/`. Streamlit `session_state` holds only UI selection. Job runners hold only an in-memory queue (lost on restart — E-06/E-07).

**Two "phases" share one database but different conventions.** Phase 1 (ingestion → passages) replaces derived data atomically under a document row lock; repositories flush and services commit. Phase 2 (extraction → knowledge) commits per execution from inside the repositories (D-10). Phase 1 treats passages as *regenerable*; Phase 2 treats passage ids as *identity*. That mismatch is the root of the P0 finding.

### Module dependency diagram

```mermaid
flowchart LR
  ui[app/ui] --> services[app/services]
  ui --> schemas[app/schemas]
  ui -. "2 direct uses (E §7)" .-> repos
  services --> repos[app/repositories]
  services --> parsing[app/parsing]
  services --> structure[app/structure]
  services --> extraction[app/extraction]
  services --> knowledge[app/knowledge]
  repos --> models[database/models]
  extraction --> knowledge
  evaluation[app/evaluation] --> services
  evaluation --> knowledge
  tools --> services
  tools --> evaluation
  tools -. "imports tests.factories (F-20)" .-> tests
  models --> base[database/models/base]
  services --> conn[database/connection] --> config[app/config]
```

No circular imports were found between packages. Dependency direction is downward everywhere except the two dotted edges.

---

## 5. Detailed Codebase Analysis

Full class/function documentation per file is in the appendices; this section records what matters for understanding and changing the system.

### Table B — Module assessment

| Module | Responsibility | Dependencies | Current problems | Recommendation |
|---|---|---|---|---|
| `app/parsing/pdf_parser.py` | Docling conversion, OCR merge, per-page isolation | Docling, PyMuPDF, Tesseract | Missing Tesseract fails whole PDF (A-13); formulas masked from OCR even when math OCR is off (A-08); all crops in RAM (A-22) | Minor refactor |
| `app/parsing/epub_parser.py` | Spine walk → blocks | ebooklib, bs4 | sup/sub flattening, MathML in prose, glued block children (A-01, A-02, A-15) | Fix (small, contained) |
| `app/parsing/text_normalizer.py` | NFC, ligatures, whitespace, de-hyphenation | — | Joins real compounds on OCR pages (A-14) | Minor |
| `app/parsing/equation/*` | Detect, convert, normalise, validate | pylatexenc, latex2mathml | Trailing comma = invalid (A-03); false equation numbers (A-04); prefixed MathML missed (A-05); `%`/`&` unescaped (A-06); weak text-layer agreement (A-07) | Fix individually; keep design |
| `app/structure/heading_detection.py`, `toc.py`, `hierarchy.py` | Heading scoring, TOC, tree | — | TOC swallows first chapter (B-02); one-way back-matter switch (B-03); English only (B-19) | Fix B-02/B-03 |
| `app/structure/segmentation.py` | Chunking | tokenizer | Unbounded equation groups (B-05); overlap stored inside passage text (B-04); ASCII sentence splitter (B-07) | Substantial refactor of identity + overlap |
| `app/services/structure_service.py` + `structure_repository.py` | Replace structure/passages | — | Deletes passages → cascades to evidence (B-01); LLM call inside a row-locked transaction (B-12) | **Redesign passage identity** |
| `app/extraction/providers.py`, `bedrock.py` | Provider adapters | urllib, boto3 | No recorded-payload tests (F-10); Bedrock discovery on every poll (C-12); input tokens under-recorded on Bedrock (G-01) | Keep; add contract tests |
| `app/extraction/parsing.py` | JSON location, envelope + content validation | pydantic | Uncaught `ValidationError` in `_build_item` (C-01) | Fix (5 lines) |
| `app/extraction/validation.py` | Source + quote checks | — | Quote optional; warnings only; 4 normalisers disagree (C-03, C-10) | Substantial (semantics) |
| `app/extraction/service.py` | One call: prompt → attempts → result | providers | Truncation "fixed" by asking for fewer items (C-09) | Minor |
| `app/services/knowledge_extraction_service.py` (942 lines) | Run orchestration | everything in Phase 2 | Largest file; `cancelled` is startable (C-06); steps outside per-pair try (C-08); liveness by timestamp (C-07) | Minor refactor + fixes |
| `app/repositories/extraction_repository.py` (657 lines) | Runs, executions, dedup, progress | — | Commits internally (D-10); `+=` counters (D-11); dedup rule (C-02); unbounded selects (D-18) | Minor refactor |
| `app/knowledge/schemas.py`, `content.py` | Typed unit content | pydantic | Only `principle` has condition/limitation slots (§10) | Keep; extend schema v2 later |
| `app/services/provenance_service.py` | Offsets, snapshot, re-verify | — | "verified" without a quote (C-03); exact-find offsets (C-10); does not touch `review_status` (D-08) | Substantial (semantics) |
| `app/services/knowledge_service.py`, `app/ui/knowledge.py` | Browse, review | — | No edit/history/reviewer (E-10); Markdown rendering of source text (E-12); misleading overview (E-13) | **New capability** |
| `app/services/job_runner.py`, `extraction_job_runner.py` | In-process queues | threads | No restart recovery, no heartbeat (E-04, E-06, E-07) | Minor (heartbeat + sweep); no broker needed yet |
| `app/evaluation/metrics.py` | Lexical metrics | — | F-03…F-06, F-17 | Fix before use |
| `database/models/knowledge.py` (730 lines) | 11 Phase 2 tables | — | Passage FK cascades (D-01); no review tables (D-02); non-unique fingerprint (D-07) | Migration required |

### Code-quality observations (CONFIRMED)

- **Two classes named `EquationService`** in `app/parsing/equation/equation_service.py:62` (Phase 1 extraction) and `app/services/equation_service.py:143` (Phase 2 binding of model readings to stored equations) — wrong-import risk (A-29).
- **Four quote normalisers** with different rules (`extraction/validation.py:37-40`, `provenance_service.py:39-40` and `:106-109`, `relationship_parsing.py:23-24`) — the same quote can be accepted at extraction and flagged at verification (C-10, repro).
- **Token estimation** is `ceil(chars/4)` in two places and drives both chunk sizes and the context budget (B-08).
- **Dead / vestigial**: `ingestion/`, `models/`, `EquationReconstruction` table (documented as a placeholder), `results.py:128,249-264` helpers, legacy columns `outcome`, `model_name`, `prompt_version` on newer tables (C-28, D-21).
- **Unpinned core dependencies** (`streamlit`, `sqlalchemy`, `alembic`, `pydantic`, `boto3`, `psycopg`) with no lock file (E-15).

---

## 6. End-to-End Workflow

### 6.1 Document processing (actual)

```mermaid
flowchart TD
  U["Upload form (ui/upload.py)"] --> V["Validate: name, ext, MIME, size, magic bytes, sha256"]
  V -->|duplicate / invalid| VX["Rejected, nothing stored"]
  V --> ST["Store original/&lt;uuid&gt;/&lt;uuid&gt;.ext atomically<br/>INSERT book + document"]
  ST --> Q["ProcessingJobRunner.submit (1 worker thread)"]
  Q --> R["PipelineService: lock document FOR UPDATE, create/resume run"]
  R --> P{"file format"}
  P -->|PDF| PDF["Docling + PyMuPDF<br/>scan detection → Tesseract per page"]
  P -->|EPUB| EP["ebooklib + BeautifulSoup<br/>⚠ sup/sub + MathML fidelity loss"]
  P -->|DOCX| DX["OMML sanitise → Docling"]
  PDF --> N["Normalise text (raw_text kept)"]
  EP --> N
  DX --> N
  N --> B[("extracted_blocks")]
  B --> EQ["Equation extraction (isolated; failure does not fail text)"]
  EQ --> EQT[("equations + PNG crops")]
  B --> SD["Structure: TOC → headings → hierarchy<br/>(optional LLM for ambiguous headings)"]
  SD --> PG["Paragraphs (cross-page joins)"]
  PG --> SG["Passages: 500/750/1000 tok, 12% overlap, per node"]
  SG --> VAL["Validation: text conservation, sizes, pages"]
  VAL --> DB[("structural_nodes, paragraphs, passages,<br/>passage_paragraphs, structure_analyses")]
  DB --> DONE["document.status = completed"]
  R -. "any stage fails" .-> ERR[("processing_errors + run.failed<br/>resume from saved text if possible")]
```

Stage enum (exact): `document_registration, parsing, ocr, normalizing, text_extraction, equation_extraction, structural_detection, paragraph_identification, passage_segmentation, persistence, validation, completed` (`database/models/processing.py:25-44`).

### 6.2 Stage-by-stage status against the brief's 20-step lifecycle

| # | Stage | Implemented? | Where information can be lost or detached |
|---|---|---|---|
| 1–2 | Registration, upload | Yes | — |
| 3 | Metadata extraction | From user input only | Typos become the unique key (`lower(title), lower(author)`) |
| 4 | File validation | Yes | No zip-bomb limits (A-10) |
| 5–6 | Parsing, text extraction | Yes | EPUB sup/sub/MathML (A-01/02); figures dropped; tables flattened; footnotes inline (B-09) |
| 7 | Page & structure preservation | Pages: PDF physical index only; EPUB/DOCX none | Printed page labels never captured (A-18) |
| 8 | Normalisation | Yes, raw kept | De-hyphenation of real compounds on OCR pages (A-14) |
| 9 | Segmentation | Yes | Oversized equation groups (B-05); section too small → 7-token passages (B-13) |
| 10 | Extraction preparation | Yes | Heading path and stored equations are not sent (B-13) |
| 11 | LLM extraction | Yes | Truncation → "return fewer items" (C-09) |
| 12 | Equation extraction (LLM) | Yes, as the 7th category, bound to Phase 1 equations | Weak binding rule (A-09) |
| 13 | Parsing + schema validation | Yes | C-01 |
| 14 | Evidence association | Yes (quote, offsets, pages, snapshot) | Offsets missing when the quote crosses a line break (C-10) |
| 15 | Classification | By construction: one call per category | Same sentence can become 3 units in 3 categories |
| 16 | Duplicate detection | Same passage only | False positives (C-02); no cross-passage merge (C-15) |
| 17 | Persistence | One commit per execution | Lost attempts on C-01 / C-24 paths |
| 18 | Human verification | Approve / reject / needs-changes | No edit, history, identity (§12) |
| 19 | Correction & approval | **Not implemented** | — |
| 20 | Retrieval | Browse, filter, `ILIKE` | No export, no semantic search |

### 6.3 Data-flow diagram

```mermaid
flowchart LR
  F[/"Book file"/] --> BL["Blocks<br/>(text, raw_text, page, bbox)"]
  BL --> PA["Paragraphs<br/>(offsets in a virtual text)"]
  PA --> PS["Passages<br/>(text incl. overlap, pages, node)"]
  BL --> EQ["Equations<br/>(LaTeX, original, crop, status)"]
  PS --> RQ["LLM request<br/>target + ±1 neighbour + chapter/section title"]
  RQ --> RS["Raw response → attempts"]
  RS --> KU["Knowledge units<br/>(typed details JSONB)"]
  KU --> EV["Evidence links<br/>(passage, quote, offsets, verification)"]
  PS --> EV
  KU --> SN["source_snapshot JSONB<br/>(survives passage deletion)"]
  EQ --> ES["equation_sources<br/>(source side of an equation unit)"]
  KU --> RL["Relationships (typed edges)"]
  KU --> FL["Review flags (machine findings)"]
  KU --> RV["review_status + metadata.review"]
  PS -. "regenerate ⇒ DELETE ⇒ CASCADE" .-> EV
```

---

## 7. Knowledge Domain and Data Model

**What is a knowledge unit?** One row in `knowledge_units`: a `knowledge_type` (7 values), projections `title`/`content`/`summary`, and `details` JSONB holding the complete typed content validated by the Pydantic model for that type (`app/knowledge/schemas.py`). It also carries `origin` (5 values), `source_status`, `validation_status`, `review_status`, `confidence`, page range and a `source_snapshot`.

**Answers to the brief's ten questions**

1. *One knowledge item* = one typed object returned by the model for one (passage, category) call that passed structural and source validation.
2. *Unit vs passage*: a passage is regenerable source text; a unit is model output. They are linked N:M through `knowledge_unit_passages`.
3. *Several units per passage*: yes, naturally (N:M).
4. *One unit, several passages*: yes — one `primary` (enforced by a partial unique index) and any number of `supporting`.
5. *Relationships*: `knowledge_relationships`, typed and directed, 11 types, same-book enforced by composite FKs, unique per (source, target, type), with own evidence passages.
6. *Classification*: not a model decision — each call asks for exactly one category and rejects items of another. Topics, tags and a category taxonomy do **not** exist.
7. *Duplicates*: see §10 — same passage only.
8. *Updates*: units are never updated in content. Only statuses and `metadata` change.
9. *Original extraction preserved*: yes, trivially (no edits), plus raw responses on attempts.
10. *Traceable to source*: yes while passages exist — book → document → chapter/section node → passage → quote with character offsets → pages. After regeneration only the denormalised `source_snapshot` and page range remain.

**Concepts requested by the brief that are not separate entities:** facts, definitions, rules, procedures, case studies, variables, topics, tags. Definitions live inside `concept` details, procedures inside `method`, variables inside `equation` details.

### Entity relationship diagram (actual schema; attributes in [appendix D](appendix/D_database.md))

```mermaid
erDiagram
    books ||--o{ documents : "CASCADE"
    books ||--o{ extraction_runs : "CASCADE"
    books ||--o{ knowledge_units : "CASCADE"
    books ||--o{ review_flags : "CASCADE"
    documents ||--o{ processing_runs : "CASCADE"
    documents ||--o{ processing_errors : "CASCADE"
    documents ||--o{ extracted_blocks : "CASCADE"
    documents ||--o{ equations : "CASCADE"
    documents ||--o| structure_analyses : "CASCADE"
    documents ||--o{ structural_nodes : "CASCADE"
    documents ||--o{ paragraphs : "CASCADE"
    documents ||--o{ passages : "CASCADE"
    documents ||--o{ knowledge_units : "CASCADE"
    extracted_blocks ||--o{ equations : "SET NULL"
    structural_nodes ||--o{ structural_nodes : "parent CASCADE"
    structural_nodes ||--o{ paragraphs : "CASCADE"
    structural_nodes ||--o{ passages : "CASCADE"
    structural_nodes ||--o{ knowledge_units : "chapter/section SET NULL"
    passages ||--o{ passage_paragraphs : "CASCADE"
    paragraphs ||--o{ passage_paragraphs : "CASCADE"
    passages ||--o{ knowledge_unit_passages : "CASCADE (the P0 edge)"
    passages ||--o{ knowledge_relationship_passages : "CASCADE"
    passages ||--o{ extraction_executions : "SET NULL"
    passages ||--o{ extraction_attempts : "SET NULL"
    passages ||--o{ extraction_passage_records : "SET NULL"
    extraction_runs ||--o{ extraction_executions : "CASCADE"
    extraction_runs ||--o{ extraction_passage_records : "CASCADE"
    extraction_runs ||--o{ knowledge_units : "SET NULL"
    extraction_executions ||--o{ extraction_attempts : "CASCADE"
    extraction_executions ||--o{ knowledge_units : "SET NULL"
    knowledge_units ||--o{ knowledge_unit_passages : "CASCADE"
    knowledge_units ||--o{ knowledge_relationships : "source/target CASCADE"
    knowledge_units ||--o| equation_sources : "CASCADE"
    knowledge_units ||--o{ equation_reconstructions : "CASCADE (unused)"
    knowledge_units ||--o{ review_flags : "CASCADE"
    equations ||--o{ knowledge_units : "SET NULL"
    equations ||--o{ equation_sources : "SET NULL"
    knowledge_relationships ||--o{ knowledge_relationship_passages : "CASCADE"
    knowledge_relationships ||--o{ review_flags : "CASCADE"
    extraction_attempts ||--o{ review_flags : "CASCADE"
```

**Inconsistencies between domain and schema**

- Passages are modelled as disposable but used as identity (D-01).
- `review_status` exists on units, relationships and the unused reconstruction table, but no entity represents a *review event*.
- Denormalised `book_id` on six tables is not constrained to equal the document's book (D-09).
- `validation_status = valid` and `source_status = verified` are stored facts whose meaning is weaker than their names (C-03).

---

## 8. Document Processing and Source Traceability

Parsing and chunking details are in §6 and appendices A/B. This section answers the traceability questions.

### Table D — Source traceability assessment

| Requirement | Current implementation | Verification result | Improvement |
|---|---|---|---|
| Trace to book / document | `book_id`, `document_id` FKs on every unit | CONFIRMED; live DB: 456/456 units linked | — |
| Trace to chapter / section | `chapter_node_id`, `section_node_id` (SET NULL) + titles in snapshot | CONFIRMED; nulled on re-detect | Stable node identity or keep titles (already in snapshot) |
| Trace to page | PDF physical page index on block → passage → unit, with `page_status` exact/partial/unknown | CONFIRMED; never invented | Capture printed page labels (A-18) |
| Trace to passage | `knowledge_unit_passages` (N:M, one primary) | CONFIRMED; live DB: 460 links, 0 units without a link | **Must survive regeneration (P0)** |
| Exact source quote | `quote` stored when the model supplies one | Live DB: 458/460 links have a quote; 16 are `invalid` (quote not found) | Require a quote; treat missing/invalid as not verified |
| Character offsets | `quote_start/quote_end` by exact `str.find` in passage text | Live DB: 412/460 links have offsets (≈ 90 %); none when the quote spans a line break (C-10 repro) | Normalised matching with offset mapping |
| Offsets into the original document | Paragraph/passage offsets refer to a virtual concatenation that is never stored (B-10) | Not usable | Anchor on block id + in-block offset |
| Evidence supports the claim | Not checked (substring presence only) | C-03 repro: invented definition + real quote = `valid` | Entailment check as a separate, labelled signal |
| Evidence survives reprocessing | `source_snapshot` JSONB survives; link rows do not | CONFIRMED by FK definition; not yet triggered in the live DB (0 orphaned executions) | See roadmap item R-01 |
| Navigate from unit to document location | Page number shown as text | No link, no page image (E §5) | Deep-link to Passages screen; show crop/page |

---

## 9. LLM Integration and Model Management

**Providers (CONFIRMED, `app/extraction/providers.py`).** One small interface with an injectable transport.

| Provider | Transport | Structured output | Notes |
|---|---|---|---|
| `ollama`, `openai`, `openai_compatible` | `urllib` → `/chat/completions` | `json_mode` or `json_schema` (non-strict) | Ollama's context length is not set on the server (C-16, INFERRED) |
| `anthropic` | `urllib` → `/v1/messages` | Prompt-only JSON (`structured_output: none` enforced by config validation) | Shipped config is inactive with a placeholder model name |
| `bedrock` | `boto3` Converse | Prompt-only JSON | Models discovered at runtime; `context_window=None` so no fit check (C-19) |

No streaming, no tool calling, no client-side rate limiter, sequential calls only.

**Model selection** is configuration-only: `config/llm_models.json` + Bedrock discovery, `EXTRACTION_MODEL_ID`, per-category `EXTRACTION_MODEL_OVERRIDES`, the UI select box, or `--model`. Switching models requires no code change. Provider-specific logic is isolated in the adapters; business logic sees a uniform request/response and a `retryable` error taxonomy.

**Retries.** One shared budget (default 2 retries = 3 calls) covers both provider errors (exponential backoff or `Retry-After`, capped at 30 s, no jitter) and validation corrections (a correction turn listing the problems).

**Execution provenance — what is recorded**

| Item | Recorded? | Where |
|---|---|---|
| Provider, model id (as reported), config id, full config snapshot | Yes, per attempt and execution | `extraction_attempts`, `extraction_executions` |
| Prompt name + version | Yes | same |
| Prompt text or hash | **No** — version immutability is by convention only (C-14) | — |
| Generation parameters | Yes | `generation_parameters` |
| Timestamps, duration, attempt/retry/validation-failure counts | Yes | same |
| Finish reason, raw response | Yes (truncated on failed attempts) | `extraction_attempts` |
| Token usage | Yes, but see G-01 | same |
| Cost | Always NULL (prices are null in every config) (C-18) | — |
| Does editing `llm_models.json` change history? | No — snapshots are frozen | `service.py:313,342` |

**G-01 (new, P2, data CONFIRMED / cause INFERRED).** In the working database the two Bedrock `us.openai.gpt-6-luna` runs record **448 input tokens across 224 attempts** and 116 across 58 (≈ 2 per call) against 259 533 and 16 534 output tokens, while Anthropic-via-gateway runs record ≈ 4 000–5 000 input tokens per call. `providers.py:319-326` reads only `usage.inputTokens`; Converse reports cache-read/-write tokens in separate fields, which is the likely cause. Any cost or efficiency figure derived from these rows is wrong.

**G-02 (P2, CONFIRMED).** Four stored runs have `provider = 'stormy'`, a gateway that no longer exists anywhere in `app/` or `config/`. Historical records are intact (snapshots), but the only published evaluation cannot be reproduced from this commit (F-02).

---

## 10. Knowledge Extraction Implementation

```mermaid
flowchart TD
  S["Start: UI job runner or CLI"] --> CR["create_run: readiness, plan, 'one active run per book',<br/>config snapshot, one pending record per passage"]
  CR --> LP{"next passage × category"}
  LP -->|cancelled?| CX["stop"]
  LP --> SK{"usable execution exists<br/>for (passage, category)?"}
  SK -->|yes| LP
  SK -->|no| CT["Context: target + N neighbours + chapter/section titles<br/>fit to window (4 chars/token), never truncate target"]
  CT --> PR["Prompt vX.Y.Z: rules + task + envelope + skeleton"]
  PR --> CALL["Provider call"]
  CALL -->|retryable error| BO["backoff"] --> CALL
  CALL --> JS["Locate JSON (fence / first-{ to last-})"]
  JS --> SV["Envelope + typed content validation (extra=forbid)"]
  SV -->|errors, budget left| COR["Correction turn"] --> CALL
  SV --> SRC["Source validation: passage ids offered? pages inside passages?"]
  SRC -->|errors, budget left| COR
  SRC --> SEM["Quote check: normalised substring → warning only"]
  SEM --> DUP{"duplicate?<br/>fingerprint or same-passage Jaccard"}
  DUP -->|yes| DSK["skip, info issue"]
  DUP -->|no| ST["Store execution + attempts + units (one commit)"]
  ST --> PV["Provenance: offsets, snapshot, verify_unit → flags"]
  PV --> REL["Optional relationship pass for the passage"]
  REL --> LP
  LP -->|5 consecutive failures| FAIL["run failed"]
  LP -->|done| FIN["completed / needs_review"]
```

### Table C — Knowledge extraction assessment

| Extraction stage | Current implementation | Validation mechanism | Identified problems |
|---|---|---|---|
| Passage selection | Scope = book / document / chapter / section; skip pairs already done in any run | — | Appendix/intro nodes cannot be a scope (B-14); skip logic keyed on passage UUID (C-04) |
| Context construction | Target + ±1 neighbour + 2 title attributes | Budget = (window − max_output) × 0.9 | Overlap text sent twice (B-04); no heading path; chars/4 estimate (B-08) |
| Prompt | 12–13 rules, per-category task, JSON skeleton; versions 1.0.0–1.2.0; no few-shot | Tests pin structure, not text | Raw passage interpolation → tag forgery (C-05 repro); only `principle` has condition/limitation slots; `inferred`/`mixed` basis allowed |
| Model call | Sequential, 7 calls per passage | Retry budget | No batching or caching (enhancement) |
| JSON location | Strip one fence or slice braces; no repair | — | Trailing text costs a correction call (C-20) |
| Structural validation | Pydantic, all-or-nothing | Yes | Uncaught error for blank/over-long quote or notes (C-01 repro) |
| Source validation | Ids must be offered; pages inside passages | Yes (hard) | — |
| Semantic validation | Quote is a normalised substring | Warning only | Quote optional; one word passes; content never compared (C-03 repro) |
| Classification | One category per call | Category mismatch rejected | Cross-category duplicates of the same sentence |
| Relationship extraction | Separate pass; endpoints must be offered ids; type allowed for both categories | Yes | Any substring quote = `extracted` (C-11); ignores rejected units (C-13) |
| Deduplication | sha256(type, primary passage, content) then Jaccard ≥ 0.85 on body words, or same title and ≥ 0.5 | — | Distinct equations/methods collide (C-02 repro); none across passages (C-15) |
| Persistence | One commit per execution; rollback then record `storage_failed` | Yes | Attempts lost on C-01/C-24 paths |
| Truncation | `finish_reason = length` detected on all providers | Correction asks for fewer/shorter items | Silent loss of knowledge (C-09) |

**Does the system distinguish explicit extraction from inference?** Partly. Each item carries a `basis` (explicit / inferred / mixed) reported by the model and `origin` on the unit; inferred items get an INFO flag (`inferred_content`, 51 open in the live DB). It is self-reported and not verified.

**Structural vs semantic.** The vocabulary is right — `validation_outcome` separates `schema_valid`, `source_invalid`, `semantic_concerns`, `unsupported_content` — and that separation should be kept. The defect is that `semantic_concerns` rests only on a quote-substring test and its absence is reported as `valid`/`verified`.

**Live data (read-only query, 1 book, 41 passages).** 456 units: 326 `valid`+`verified`, 114 `uncertain`+`verified`, 16 `uncertain`+`invalid`. 342 attempts: 14 `schema_invalid`, 1 with `finish_reason = length`. 198 open review flags, the largest groups being model-reported (`uncertain_extraction` 57, `inferred_content` 51).

---

## 11. Equation and Specialized Extraction

Equations pass through **two** subsystems that are linked but independent.

```mermaid
flowchart TD
  subgraph P1["Phase 1 — app/parsing/equation (no LLM)"]
    D{"format"} -->|PDF| F["Docling formula items + small wide pictures"]
    F --> EN["Formula enrichment model → LaTeX<br/>fallback: math OCR on crop"]
    D -->|EPUB| M["&lt;math&gt; (TeX annotation preferred), $…$, formula-like &lt;img&gt;"]
    D -->|DOCX| O["m:oMath → LaTeX (display iff oMathPara)"]
    EN --> FN["normalise → number detection → validate → identity hash"]
    M --> FN
    O --> FN
    FN --> LK["link: block, section, before/after text,<br/>'where …' block as definitions_text"]
    LK --> T[("equations + PNG crop")]
  end
  subgraph P2["Phase 2 — 'equation' knowledge category (LLM)"]
    PX["Passage text → equation prompt"] --> RD["Model reading: expression, latex, variables, meaning"]
    RD --> CK["original_expression must be a substring of the passage (warning)"]
    CK --> BD["Bind to a stored equation (services/equation_service.py)"]
    BD --> KU[("knowledge_unit type=equation")]
    BD --> ES[("equation_sources: source LaTeX, crop ref, context, capture_status")]
  end
  T --> BD
  ES --> FLG["flags: incomplete_equation / ambiguous_equation / equation_needs_review"]
```

**What Phase 1 "valid" means** (`equation_validator.py:81-144`): non-empty, no blocklisted command, pylatexenc parses, `\left`/`\right` balanced, no trailing operator, latex2mathml converts; for model-produced LaTeX additionally confidence ≥ 0.70 *or* agreement with the PDF text layer.

**The three levels of correctness**

| Level | Checked? | How |
|---|---|---|
| 1. Transcription (symbols match the source) | Weakly | Text-layer letter/digit containment — counts letters inside command names and ignores Greek, so `\frac{7}{9}` "agrees" with `a c` (A-07 repro) |
| 2. Interpretation (mathematical meaning) | No | — |
| 3. Explanation (variables, relationship described correctly) | No | Variables come from the LLM in Phase 2 and are not validated against anything |

Rendering success is not treated as correctness by the code's own vocabulary (good), and an incomplete equation can never be `valid` (good). But a syntactically valid wrong transcription is stored as `valid`.

**Confirmed equation defects (all reproduced by probe):** A-03 trailing comma → INVALID; A-04 `y = f(2)` gets equation number 2; A-05 namespace-prefixed MathML ignored; A-06 `%` and `&` emitted raw (`50%+3` validates as VALID but is a LaTeX comment); A-17 `$5, i.e., 5$` becomes an equation; A-09 Phase 2 binding has no minimum length, so a stored `x` matches most readings.

**Not implemented:** inline maths in PDFs (A-19), variable/unit parsing (A-20), stored MathML, distinction between equation / inequality / identity / definition / derivation (only `display` vs `inline` and `numbered`), AI reconstruction (table exists, nothing writes to it — by design).

Live data: 18 stored equations, 52 equation units, 6 `equation_sources` rows; open flags `incomplete_equation` 18, `equation_needs_review` 13, `ambiguous_equation` 6.

---

## 12. Human Verification and Knowledge Quality

```mermaid
flowchart TD
  K["Knowledge screen: filter / search / pick unit"] --> SH["Shows unit + quote + 'quote found' + passage text + flags"]
  SH --> VS["Verify sources → recompute source_status, auto-resolve flags"]
  SH --> RF["Resolve flag (unit flags only, fixed note)"]
  SH --> DEC{"Decision"}
  DEC --> AP["Approve"]
  DEC --> RJ["Reject"]
  DEC --> NC["Needs changes"]
  DEC --> RS["Reset"]
  AP --> W["review_status := …<br/>metadata.review := {status, note, at} (overwritten)"]
  RJ --> W
  NC --> W
  RS --> W
  W -. "not implemented" .-> X1["edit content"]
  W -. "not implemented" .-> X2["review history / reviewer identity"]
  W -. "not implemented" .-> X3["relationship or attempt-flag review in UI"]
```

`review_status` values: `unreviewed, approved, rejected, needs_changes`. Any transition is allowed from any state. `review_flags` are machine findings (17 codes; `open → resolved | dismissed`), explicitly "not a review workflow" (model docstring).

### Table E — Human verification assessment

| Requirement | Current implementation | Status | Recommendation |
|---|---|---|---|
| View extracted knowledge | Knowledge screen with filters, search, pager | Implemented | Keep |
| View original source passage | Quote, found/not-found, passage text on the same page | Implemented | Render as plain text, not Markdown (E-12) |
| Navigate to document location | Page number as text | Missing | Link to Passages screen; show crop / page image |
| Compare source vs extraction | Stacked, not side by side; no highlight of the quote span | Partial | Highlight `quote_start..quote_end` |
| Edit extracted content | — | **Not implemented** | Versioned edits; original immutable |
| Approve | Button | Implemented | Block or warn when `source_status = invalid` or error flags are open (D-08) |
| Approve with changes | — | **Not implemented** | Follows from edit |
| Reject | Button | Implemented | Capture a reason code |
| Flag ambiguous / needs investigation | `needs_changes` only; a person cannot raise a flag | Partial | Add `needs_investigation` + human-raised flags (`raised_by` already allows `human`) |
| Review comments | One overwritable note | Partial | Append-only events |
| Previous decisions | — | **Not implemented** | `review_events` table |
| Who decided | — (no user concept at all) | **Not implemented** | Reviewer name at minimum, even without auth |
| When | ISO string in JSON; shown only if a note exists | Partial | Proper column |
| Original LLM output preserved on correction | N/A (no edit); raw responses kept on attempts | Preserved by absence | Keep `details` of the original immutable |
| Relationship review | Service method exists, no UI | Not integrated | Add to UI |

Target lifecycle mapping: *Pending* = `unreviewed` ✓ · *Approved* ✓ · *Approved with changes* ✗ · *Rejected* ✓ · *Needs investigation* ≈ `needs_changes` (different meaning).

**Verification dimensions (brief §22).** A reviewer can judge *source accuracy* and, by reading, *factual fidelity*, *semantic accuracy* and *completeness* — but can record only one overall status. *Classification*, *duplication* and *relationship validity* cannot be corrected (no edit, no merge, no relationship review UI). *Mathematical correctness*: the Equations screen is read-only. The system never claims to check the external truth of the author's claims, which is correct.

**Quality dashboard feasibility.** Reliable today from stored data: unit counts by type/status, pending/approved/rejected, flags by code, schema-failure and retry rates per model and prompt version (attempt rows carry both). **Not** reliably computable: semantic accuracy, completeness, duplicate rate, source-verification *rate in the strong sense* — these need human review data that does not exist yet (0 of 456 units reviewed) and corrected-vs-original pairs (no edit feature). Model `confidence` is self-reported and must not be presented as a quality metric. Token/cost figures are currently unreliable (G-01, C-18) and run counters can drift (D-11).

---

## 13. Database and Persistence Assessment

22 tables; UUID keys; `timestamptz` everywhere; enumerations as `varchar` + CHECK; JSONB for typed content and snapshots; no row versioning, no soft delete; `updated_at` maintained by the ORM only. Migrations: 10 revisions, single linear head, all downgrades implemented, no upgrade destroys data; the application database is at head (queried). No model/migration drift found by manual comparison; `tests/test_migrations.py` checks tables/columns but not CHECK constraints or server defaults (D-23).

### Table F — Database assessment

| Entity | Purpose | Relationships | Design concerns |
|---|---|---|---|
| `books` | Logical work | → documents, units, runs | Unique on lowercased title+author, typed by the user |
| `documents` | Uploaded file | book CASCADE | Global unique sha256: same file cannot belong to two books (D-25); deleting cascades to all knowledge and reviews (D-03) |
| `processing_runs` / `processing_errors` | Phase 1 run + errors | document CASCADE | Staleness measured from `started_at` (E-04); full tracebacks stored (A-28) |
| `extracted_blocks` | Normalised text | document CASCADE | Good: `raw_text` kept |
| `equations` | Phase 1 equations | document CASCADE, block SET NULL | — |
| `structural_nodes`, `paragraphs` | Tree + paragraphs | CASCADE chain | `node_type`, `kind` without CHECK (D-19); random UUIDs per run (B-11) |
| `passages`, `passage_paragraphs` | Chunks | node CASCADE | Regenerable yet used as identity (D-01); overlap inside `text` (B-04) |
| `structure_analyses` | Status + config per document | 1:1 | — |
| `extraction_runs` | Run header + counters | book CASCADE | Counters by `+=` (D-11); no partial unique index for "one active run" (D-05) |
| `extraction_executions` / `extraction_attempts` | Call + per-request records | run CASCADE, passage SET NULL | Strong provenance; legacy duplicate columns (D-21) |
| `extraction_passage_records` | Per-run progress | run CASCADE | Left `processing` on mid-passage cancel (C-26) |
| `knowledge_units` | All knowledge | book/document CASCADE; others SET NULL | Fingerprint index non-unique (D-07); review data in JSON (D-02); whole-JSON read-modify-write (D-12) |
| `knowledge_unit_passages` | Evidence | unit CASCADE, **passage CASCADE** | The P0 edge |
| `knowledge_relationships` (+ passages) | Typed edges | composite FKs CASCADE | Symmetric duplicates only prevented in code (D-14) |
| `review_flags` | Machine findings | exactly-one-target CHECK | No `resolved_by`; find-then-insert race (D-13) |
| `equation_sources` | Source side of equation units | unit CASCADE | Good separation |
| `equation_reconstructions` | Placeholder | unit CASCADE | Unused |

**Transactions.** Sessions are per interaction / per job with `expire_on_commit=False`, `autoflush=False`. Only the document row is ever locked. Phase 1 is atomic per replace. Phase 2 commits per execution, which is the right granularity for resumability, but the commit calls live inside repositories and helper services default to `commit=True` (D-10), and a run and its passage records are committed separately (D-06).

**Concurrency gaps (CONFIRMED by reading; not reproduced under load):** cancel lost if it arrives after the last status check (D-04); two sessions can start two runs for one book (D-05); dedup is check-then-insert (D-07).

**What is destroyed by ordinary user actions**

| Action | Destroyed |
|---|---|
| Delete document (confirmed in UI) | All Phase 1 data **and all knowledge units, relationships, flags and review decisions** of that document; the confirmation text and docstring do not mention knowledge (D-03) |
| Detect structure again / Regenerate passages (no confirmation) | All evidence link rows and relationship evidence; node references nulled (B-01) |
| Delete an extraction run | Executions and attempts only; units survive |

`integrity_service` reports (never repairs) and covers Phase 1 only; nothing checks Phase 2 invariants such as "every unit has a live primary source link".

---

## 14. API and Frontend Assessment

**There is no API.** No FastAPI/Flask/uvicorn anywhere. All "endpoints" are Streamlit callbacks, so the brief's endpoint table (method, route, auth, pagination, versioning, rate limiting) has no subject. The service layer is, however, already shaped so that an API could call it — screens mostly construct a service and call one method.

**Screens** (`app/main.py:25-34`): Library, Upload, Structure, Passages, Processing, Equations, Extraction, Knowledge. Only the selected screen runs. Polling uses `st.fragment(run_every=2–3 s)` while a job is active. No `st.cache_data`, so no cached staleness. The complete control-by-control table (control → file:line → backend call → effect) is in [appendix E](appendix/E_ui_pipeline_security.md); no dead buttons were found.

**Frontend defects**

| ID | Problem | Evidence |
|---|---|---|
| E-02 (P1) | Processing screen: `processing_document` is reset to the previously remembered document before the selectbox is created, so a new choice is discarded | `ui/processing.py:64-73` — CONFIRMED by reading; not reproduced in a live session; no test changes this widget |
| E-03 (P0 with B-01) | Destructive "Detect structure again" / "Regenerate passages" run immediately; caption does not mention knowledge | `ui/structure.py:138-144,168-183` |
| E-04 (P1) | A run older than 120 min is offered for restart even while alive; starting fails the live run | `document_processing_service.py:237-239` |
| E-05 (P2) | Equation re-extraction is immediately "stale" | `document_processing_service.py:479,501-503` |
| E-12 (P2) | Passage and model text rendered through Markdown; quote wrapped in `**` — reviewers may see altered source text, embedded links/images render | `ui/knowledge.py:211,213,303,386,394-398` |
| E-13 (P2) | Overview counts are per book on a per-document screen; failures capped at 20 but shown as total | `knowledge_service.py:187-203` |
| E-18 (P3) | Several service calls outside try/except → raw tracebacks | listed in appendix E |
| Missing UI for existing backend | Flag dismiss, relationship review, resume takeover, attempt/relationship flag lists | E-11 |

---

## 15. Functional Verification Results

### 15.1 Workflows

| Workflow | Method | Result |
|---|---|---|
| A. Document ingestion | Existing e2e + pipeline tests against the test DB with real Docling on generated PDFs (my run, models present offline) | **VERIFIED** for synthetic PDFs. Real-book fidelity NOT VERIFIED; EPUB fidelity **FAILED** (A-01/A-02) |
| B. Knowledge extraction | Pipeline tests with a scripted provider; read-only inspection of 9 real runs in the app DB | Mechanics **VERIFIED**; C-01 and C-02 **FAILED** by probe; live extraction not executed (would send book text to an external provider — not authorised) |
| C. Equation extraction | Tests (1 real-model test passed) + probes | **PARTIALLY VERIFIED**; A-03…A-07, A-17 **FAILED** by probe |
| D. Human verification | `test_knowledge_ui.py` (approve/reject with note) | Approve/reject/reset **VERIFIED**; edit, history, identity **NOT IMPLEMENTED** |
| E. Model switching | Config tests; stored runs show ollama, bedrock and a gateway provider recorded correctly per attempt | Config-level **VERIFIED**; live comparison not executed; token accounting **FAILED** for Bedrock (G-01) |

### 15.2 Documentation vs reality

| Claim | Source | Finding |
|---|---|---|
| "1435 passed, 7 skipped" | `docs/phase2/completion-report.md:3,75` | Now **1444 passed, 7 skipped** (stale by 9; G-04) |
| Evaluation datasets "manually reviewed", "never produced by a model" | `completion-report.md:32`, `evaluation-report.md:3,21` | Both datasets are `status: draft`, prepared by an AI assistant (F-01) |
| "15/17 … concepts 9/9, principles 5/7"; "45 reference units" | `evaluation-report.md:35,39` | Sums to 14/16; file has 46 (F-13) |
| "Precision 74.1 %" | `evaluation-report.md` | Cannot be lowered by hallucinated units, by construction (F-06 repro) |
| Equations "100 % (5/5)" | result md `:128-133` | 6 reference equations; unfound ones are excluded from the denominator (F-05) |
| "Scales linearly" | `performance.md:13-18` | Two single runs (F-23) |
| No knowledge browser / search / relationship extraction | `README.md:314` | Outdated — all three exist (E-19) |
| Relationship type `explains`, origin `system` | `README.md:460` | Do not exist (C-27) |
| "Screens only call services" | README | Two direct repository uses in UI |

---

## 16. Testing and Quality Assurance

**Execution record.** `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m pytest -p no:cacheprovider -q --durations=25` → **1444 passed, 7 skipped, 41 warnings, 122.39 s**. The 7 skips are `test_structure_sample_book.py` ("the sample book is shorter than the excerpt used by this test"). Output: [`appendix/pytest_run_2026-11-29.txt`](appendix/pytest_run_2026-11-29.txt).

**Isolation (CONFIRMED, `tests/conftest.py`).** Tests use `<app db>_test` (or `TEST_DATABASE_URL`), refuse any name without `_test`, build the schema with real migrations, `TRUNCATE … CASCADE` after each test, use `tmp_path` for storage, and an autouse fixture makes the application engine raise. Side effects: three test databases are created on the developer's Postgres server and never dropped. All LLM/network transports are faked. Not parallel-safe. With `TEST_DATABASE_URL` set, migration fixtures would `downgrade base` on the shared test DB (F-09).

### Table G — Testing assessment

| Component | Existing tests | Test results | Missing tests |
|---|---|---|---|
| Upload / storage | Validation, dedupe, rollback, 4-thread race, traversal keys | Pass | Zip bombs, huge files |
| PDF parsing / OCR | Real Docling on generated PDFs; mocked Tesseract + 3 real | Pass | Real books, rotation, multi-column, large documents |
| EPUB / DOCX | Walker and mapping units | Pass | sup/sub, MathML in prose, prefixed MathML (A-01, A-02, A-05) |
| Equations | Normaliser, validator, extractors; 1 real-model test | Pass | A-03, A-04, A-06, A-07, A-17 cases |
| Structure | ≈ 220 unit/service tests | Pass (7 sample-book skips) | B-02, B-03, B-05, B-07; passage offsets |
| Extraction service | Retry, correction, truncation, auth-not-retried (41) | Pass | Blank/over-long quote (C-01) |
| Extraction pipeline | Scopes, failure isolation, cancel, dry run (49) | Pass | Cancel-while-queued, restart, two workers, re-extraction after regeneration |
| Providers | Request/response shape via fake transport | Pass | Recorded real payloads; real transport (F-10) |
| Dedup | Fingerprint, similarity | Pass | Two distinct equations/methods from one passage (C-02) |
| Provenance | Verify, flags, snapshots | Pass | Normaliser agreement (C-10) |
| Database | Constraints, 36 FK delete rules pinned, migration round trip | Pass | CHECK/default drift; per-revision downgrade with data |
| UI | `AppTest` for all 8 screens with fake runners | Pass | Changing the Processing selectbox (E-02); polling; `main.py` itself |
| Review | Approve / reject with note, undo | Pass | Everything else (not implemented) |
| Evaluation | Metrics and runner with a reference-scripted model | Pass | Adversarial cases (F-03…F-06) — the harness validation is circular (F-12) |
| Security | Traversal, MIME | Pass | Markup injection, prompt-tag forgery, auth (n/a) |

**Assessment.** Coverage of *mechanics* is strong and tests assert behaviour, not just execution. The gaps are systematic: (1) nothing crosses the Phase 1 ↔ Phase 2 boundary after knowledge exists; (2) no real provider payloads; (3) fixtures are entirely synthetic; (4) a green run offline can hide ≈ 40 skipped real-parser tests on a machine without Docling models (F-11). A passing suite therefore says little about extraction *quality*.

---

## 17. Security, Reliability and Performance

### Security (evidence only)

| ID | Sev | Finding | Evidence |
|---|---|---|---|
| E-01 | High if network-reachable; Low on localhost | No authentication or authorisation; anyone reaching the port can delete documents and start paid LLM runs | `app/main.py`; Streamlit bind address not set in `.streamlit/config.toml` (default behaviour not verified here) |
| E-14 / D-24 | Medium | Postgres published on `0.0.0.0:5432` (observed in `docker ps`) | `docker-compose.yml:9-10` |
| A-10 | Medium | No uncompressed-size / member-count limit for EPUB/DOCX zips | `file_validation.py:106-129` |
| C-05 | Medium | Book text interpolated raw into `<passage>` tags; forged structure reproduced. Mitigated by id/enum validation, amplified by C-03 | `prompts.py:114` |
| E-12 | Low–Medium | Untrusted text rendered as Markdown (links, remote images) | `ui/knowledge.py` |
| A-11 | Low | PIL `DecompressionBombError` not caught → loses all equations of an EPUB | `equation_service.py:166-173` |
| C-29 | Low | `extra_params` snapshotted verbatim; `http://` allowed for hosted base URLs | `model_config.py:72,103` |
| — | Info | Sending book text to hosted providers is inherent to the feature; there is no per-book "local only" switch | — |

**Verified as sound:** no secrets in tracked files (regex scan of repo, docs, tests, evaluation); keys referenced by env-var name only and never stored in snapshots (tests assert it); 401/403 messages omit the response body; `SecretStr` for the database URL; ORM everywhere (f-string SQL only in dev tools/tests with config-derived identifiers); search wildcards escaped; path-traversal guard in storage; hardened XML parsers (`resolve_entities=False`); the single `unsafe_allow_html` is a constant stylesheet. `.env` was not read. Dependency CVE scanning was not performed (no network; no lock file to scan).

### Reliability

| Scenario | Behaviour | Gap |
|---|---|---|
| Parser failure | Converted to FAILED result; per-page/chapter isolation | Missing Tesseract fails the whole PDF (A-13) |
| LLM failure | Typed errors, bounded retries, circuit-break after 5 consecutive failures | — |
| Malformed output | Correction turn, then `needs_review` with the raw response kept | C-01 path loses the record |
| Storage failure mid-execution | Rollback, then a `storage_failed` execution row | — |
| Process restart | Rows stay `processing`; recovery is lazy and partly manual | No startup sweep, no heartbeat (E-06, E-07, C-07) |
| Long run | Considered stale after 120 min (processing) / 15 min without update (extraction) | A live run can be restarted or duplicated (E-04, C-07) |
| Cancel | Checked between calls | Queued-then-cancelled still runs (C-06); late cancel overwritten (D-04) |
| Duplicate requests | Row lock for processing | None for extraction resume / equation re-extract (E-09) |

### Performance

Nothing was profiled in this audit; all items are **inferred from code** unless stated.

- **Measured by the project** (`docs/phase2/performance.md`, two single runs with a scripted model): 3.5 s / 2 581 queries at 60 passages; 19.6 s / 12 819 queries at 300. That is ≈ 43 queries per passage — fine at this scale, and dominated in practice by LLM latency.
- **LLM cost driver:** 7 sequential calls per passage, each resending the passage, neighbours and a ≈ 4.7 k-character system prompt; no batching, no prompt caching, no parallelism. For a 400-passage book that is ≈ 2 800 calls.
- **Wasted tokens:** overlap text sent twice (B-04).
- **Memory:** whole-document Docling conversion and all crops held in RAM (A-22); unbounded selects including raw responses (D-18).
- **Algorithmic:** several O(nodes × paragraphs) scans (B-16) and an unscoped `NOT IN` (D-16) — only relevant for very large books.
- **UI:** Bedrock discovery (STS + list calls) on every 2-second poll when a Bedrock model is selected (C-12).

---

## 18. Code Quality and Refactoring Opportunities

### Table H — Refactoring assessment

| Component | Current problem | Proposed refactoring | Priority | Risk |
|---|---|---|---|---|
| Passage identity (`segmentation.py`, `structure_repository.py`, `knowledge.py` FKs) | Random UUIDs per run; DELETE + CASCADE removes evidence; dedup/skip keyed on passage id | Deterministic passage key (content hash + node path + ordinal) and upsert instead of delete/insert; evidence FK `SET NULL` + keep quote/snapshot; guard in UI/service | P0 | Medium — migration + touches both phases |
| Validity vocabulary (`validation.py`, `provenance_service.py`) | `valid`/`verified` without evidence | Require a quote for `verified`; minimum quote length; introduce `unverified_no_quote`; single shared normaliser with offset mapping | P1 | Low–Medium — changes status distributions |
| Review (`knowledge_repository.set_review`, `ui/knowledge.py`) | Overwritten JSON note; no edit/history/identity | `review_events` (append-only) + `knowledge_unit_revisions`; original immutable | P1 | Medium — new tables + UI |
| Dedup (`extraction_repository.find_duplicate`) | Word-set Jaccard, title ignored | Type-aware comparison (equations by normalised expression; methods by steps); record skipped candidates instead of dropping | P1 | Low |
| `_build_item` (`extraction/parsing.py`) | Uncaught `ValidationError` | Build inside the try, convert to issues | P1 | Very low |
| EPUB text (`epub_parser.py`) | sup/sub and MathML flattening | Emit `^{}`/`_{}` or Unicode; skip `<math>` children and insert the LaTeX once | P1 | Low |
| Equation validator / normaliser | A-03, A-04, A-06, A-07 | Targeted fixes with regression tests | P1 | Low |
| Job runners | No heartbeat, no startup recovery, `cancelled` startable | `heartbeat_at` column, sweep on runner creation, remove `cancelled` from startable-by-worker | P2 | Low |
| Transaction ownership (Phase 2 repositories) | Repositories commit; helpers default `commit=True` | Services own commits (unit-of-work), as in Phase 1 | P2 | Medium — many call sites; well tested |
| Quote normalisers | Four variants | One module used by extraction, provenance, relationships, evaluation | P2 | Low |
| Evaluation metrics | Substring matching, biased denominators | Word-boundary matching, all required refs in recall, all reference equations in denominator, precision over all passages | P1 (before any quality claim) | Low |
| `knowledge_extraction_service.py` (942 lines) | Orchestration + policy + wiring in one class | Extract run-lifecycle and per-pair execution; only when touching it for C-06/C-08 | P3 | Low |
| Two `EquationService` classes | Name clash | Rename the Phase 2 one (e.g. `EquationBindingService`) | P3 | Very low |
| Dead code and tracked crops | `ingestion/`, `models/`, unused helpers, 435 PNGs | Remove; `git rm --cached storage/equations` | P3 | Very low |
| Dependencies | Unpinned, no lock | Pin and lock | P2 | Low |

**Deliberately not recommended:** microservices; a message broker (one worker thread is adequate for a single-user tool once heartbeats exist); replacing Streamlit; an ORM/repository rewrite; LangChain-style abstractions (the current adapters are smaller and clearer); enabling pgvector features without a retrieval requirement.

---

## 19. Existing vs Recommended Architecture

The current architecture (§4) is appropriate for the product's actual scale — one user, one machine, books processed one at a time. **The recommendation is to keep the monolith and its layering and to change four things**: passage identity, evidence semantics, a review subsystem, and job liveness. Everything else is local repair.

| Class | Components |
|---|---|
| 1. Keep unchanged | Upload/validation/storage; PDF pipeline shape; `raw_text` preservation; provider interface + transport injection; retry budget and error taxonomy; config snapshots; four-outcome validation vocabulary; equation "honesty model" (`equation_sources`, no reconstruction); FK delete-rule tests; migrations discipline; test-DB guard |
| 2. Minor refactoring | EPUB walker; equation validator/normaliser; `_build_item`; dedup rule; job runners (heartbeat + sweep); Bedrock discovery caching and token accounting; quote normaliser unification; UI error handling; README |
| 3. Substantial refactoring | Passage identity and regeneration; evidence verification semantics; transaction ownership in Phase 2; evaluation metrics |
| 4. Architectural redesign | None required |
| 5. Missing capabilities to add | Review events + unit revisions (edit, approve-with-changes, history, reviewer); cross-passage canonicalisation of duplicate units; export; printed page labels; Phase 2 integrity checks; optional semantic support check (labelled as model-judged) |

### Proposed target architecture (PROPOSED — not implemented)

```mermaid
flowchart TB
  subgraph FE["Streamlit UI (unchanged shell)"]
    S1["Existing 8 screens"]
    S2["NEW: Review workspace<br/>side-by-side source/unit, edit, history"]
    S3["NEW: Quality view<br/>from review events only"]
  end
  subgraph SVC["Application services (commit ownership here)"]
    ING["Ingestion + Processing (as today)"]
    SEG["Structure + Segmentation<br/>CHANGED: stable passage keys, upsert"]
    EXT["Extraction orchestration (as today, lifecycle fixes)"]
    EVD["CHANGED: Evidence service<br/>one normaliser, offsets, strict 'verified'"]
    REV["NEW: Review service<br/>events, revisions, reviewer"]
    JOB["CHANGED: Job runners + heartbeat + startup sweep"]
    INT["CHANGED: Integrity checks for Phase 2"]
  end
  subgraph DOM["Pure domain (unchanged packages)"]
    P[parsing] --- ST[structure] --- EX[extraction] --- KN[knowledge]
    EV["evaluation — CHANGED metrics"]
  end
  subgraph LLM["Provider adapters (unchanged interface)"]
    A1[OpenAI-compatible] --- A2[Anthropic] --- A3[Bedrock]
    CT["NEW: recorded-payload contract tests"]
  end
  subgraph DB["PostgreSQL"]
    T1[("existing 22 tables")]
    T2[("NEW review_events")]
    T3[("NEW knowledge_unit_revisions")]
    T4[("CHANGED passages.stable_key;<br/>evidence FK SET NULL")]
  end
  FE --> SVC --> DOM
  SVC --> DB
  EX --> LLM
```

**Why this is better.** It removes the only way ordinary use destroys provenance; it makes the stored statuses mean what they say; it gives human decisions a durable record, which is also the only legitimate data source for quality metrics; and it does so without adding a process, a framework or a service boundary. **Migration considerations** are in the roadmap (the passage-key change needs a back-fill for the existing 41 passages / 460 evidence links, and should be validated with the project's own `tools/check_migrations_on_copy.py`).

---

## 20. Prioritized Improvement Roadmap

The full roadmap with the nine required fields per item (priority, problem, evidence, recommendation, affected components, dependencies, risk, testing, benefit) is in [`STAGE2_ROADMAP.md`](STAGE2_ROADMAP.md). Summary of order:

1. **Stop the bleeding (P0):** guard regeneration and document deletion when knowledge exists.
2. **Correctness fixes (P1, small):** C-01, C-02, A-01/A-02, A-03–A-07, E-02, E-04.
3. **Truthful evidence (P1):** strict `verified`, one normaliser, offsets.
4. **Stable passages (P0 root cause):** deterministic keys + FK change + back-fill.
5. **Review subsystem (P1):** events, revisions, reviewer, UI.
6. **Evaluation repair (P1):** metric fixes, human-reviewed dataset, per-run attribution.
7. **Reliability (P2):** heartbeat/sweep, cancel semantics, transaction ownership, token accounting.
8. **Longer term (P3):** canonicalisation across passages, export, page labels, hardening for multi-user use.

---

## 21. Final Assessment

No numerical scores are given; no measurement methodology exists that would justify them.

| Dimension | Assessment | Basis |
|---|---|---|
| Functional completeness | Ingestion → extraction → browse is complete. Correction, review history, export and semantic search are absent | §3 |
| Architectural quality | Good. Clear layers, downward dependencies, pure domain packages. One structural flaw: regenerable passages used as identity | §4, §18 |
| Knowledge extraction reliability | Mechanically robust; semantically unverified. Quality on real books is **unknown** — the only evaluation is n = 17 on AI-drafted references with biased metrics | §10, §15 |
| Source traceability | Strong design (quote, offsets, pages, snapshot, re-verification) undermined by cascade deletion on regeneration and by "verified" without a quote | §8 |
| Equation extraction reliability | Careful provenance; transcription only weakly checked; several confirmed defects; meaning and explanation unchecked | §11 |
| LLM integration quality | Good: isolated adapters, config-only switching, frozen snapshots, bounded retries. Gaps: no contract tests, prompt text not hashed, token accounting wrong on Bedrock, cost never computed | §9 |
| Human verification | Minimal: a status and a note. Not auditable | §12 |
| Database integrity | Strong constraint discipline and migrations. Weaknesses: the passage cascade, application-only dedup, a few check-then-insert races | §13 |
| Testability | High. Pure functions, injectable transports, real-DB tests, 1444 passing | §16 |
| Security | Adequate for single-user localhost; not deployable beyond that without auth and network changes | §17 |
| Performance | Adequate at current scale (1 book, 41 passages). Sequential 7-calls-per-passage design will dominate time and cost on full books | §17 |
| Maintainability | Good; consistent style and docstrings that explain intent. Risks: two very large modules, unpinned dependencies, stale docs | §5, §18 |
| Future scalability | Single-process, single-worker by design. Sufficient until multi-user or multi-book concurrent use is a requirement | §19 |

---

## 22. Outstanding Questions and Limitations

**Not executed (by design / authorisation)**

- No live LLM extraction: it would send book content to an external provider. Extraction quality on real text is therefore unverified by this audit.
- No Streamlit session: UI findings (notably E-02) are from code reading and the existing `AppTest` suite.
- No concurrency or crash reproduction: D-04, D-05, D-06, E-06, E-07, C-06 are confirmed by reading only.
- No profiling; no dependency vulnerability scan; `.env` not read.
- Real-book parsing fidelity (multi-column, rotated pages, printed page labels) not assessed — all fixtures are synthetic. A-34 (page rotation / crop-box offsets) is UNKNOWN.

**Questions for the developer**

1. Is single-user localhost the intended deployment? (Decides the priority of E-01/E-14.)
2. Should a re-extracted unit *replace*, *version* or *sit beside* an approved one? (Decides C-13 and the revision model.)
3. Is cross-passage merging of the same concept wanted, or are per-passage occurrences the intended model (the code comment says "a separate occurrence")?
4. What is `stormy`? Should historical runs with that provider remain reproducible, and should the docs that depend on it be withdrawn?
5. Is pgvector kept for a planned retrieval feature? If not, it is an unnecessary install-time requirement (D-22).
6. Should the 435 tracked equation crops (content of real books) be in the repository at all?
7. Which non-English languages, if any, must be supported? (B-07, B-19.)
8. Are the 7 always-skipped sample-book tests expected, or is the stored sample the wrong file?

**Residual uncertainty.** I re-read the cited lines and/or re-ran the probe myself for B-01/D-01, D-02, D-03, C-01, C-02, C-03, C-06, C-10, E-02, E-04 and the parsing/equation items A-01–A-07, A-15, A-17. The evaluation-metric reproductions (F-03–F-06) were run by the subsystem auditor only. The remaining P2/P3 findings were read once by a subsystem auditor and are recorded with their own confidence labels in the appendices.
