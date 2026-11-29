# Audit E — entry points, Streamlit UI, pipeline orchestration, background jobs, human review, security

Method: static code reading only. Nothing was executed (no pytest, alembic, streamlit, docker, DB, network, LLM). `.env` was not read.
"CONFIRMED" = verified by reading the cited lines; it does not mean reproduced at runtime. "INFERRED" = follows from the code plus framework behaviour I did not execute.
Paths are relative to the repo root.

## 1. Entry points and wiring

| How | Command | Evidence |
|---|---|---|
| Web UI (only interactive interface) | `streamlit run app/main.py` | app/main.py:1-60, README.md:105 |
| DB connection check | `python -m database.connection` | database/connection.py:64-67 |
| Migrations | `alembic upgrade head` (URL from settings) | database/migrations/env.py:18-21 |
| Database | `docker compose up -d` (pgvector/pgvector:pg16) | docker-compose.yml:1-22 |
| Model check CLI | `python -m app.extraction.check [--model --extract --all]` | app/extraction/check.py:117 |
| Extraction CLI | `python -m tools.extract_knowledge` (--book --document --chapter --section --outline --runs --status --passages --resume --relationships --verify-sources --types --model --models-file --limit --offset --context --force --dry-run --yes) | tools/extract_knowledge.py:122-141, 250 |
| Evaluation CLI | `python -m tools.evaluate_extraction` | tools/evaluate_extraction.py:196 |
| Benchmark | `python -m tools.benchmark_extraction` (creates/drops a `_benchmark` DB) | tools/benchmark_extraction.py:60, 239, 244 |
| Migration round-trip check | `python -m tools.check_migrations_on_copy` | tools/check_migrations_on_copy.py:66-75, 152 |
| Equation tools | `python -m tools.evaluate_equations`, `python -m tools.compare_math_engines` | tools/evaluate_equations.py:95, tools/compare_math_engines.py:66 |
| Tests | `pytest` (needs PostgreSQL; `_test` DB) | pytest.ini:1-10, tests/conftest.py:35-46 |

- HTTP API: **none**. No FastAPI/Flask/Django/uvicorn/aiohttp import anywhere in app/, database/, tools/, tests/, requirements.txt (grep). Streamlit is the only interface besides the CLIs.
- Config: pydantic-settings `Settings(BaseSettings)`, `env_file=PROJECT_ROOT/.env`, `extra="ignore"`, cached with `lru_cache` (app/config.py:11-18, 132-134). Env names are the upper-cased field names; only `DATABASE_URL` is required (`SecretStr`, app/config.py:20). Missing → main.py:48-56 shows a configuration error and stops. Extraction/LLM settings are derived in app/extraction/settings.py (not in my scope).
- DB: one process-wide engine via `lru_cache` (database/connection.py:25-27), `pool_pre_ping`, UTC session option, 3 s connect timeout (16-22). `get_session()` builds a new `sessionmaker` per call (30-31). `session_scope()` closes always, callers commit (34-44).
- Wiring: no DI container. UI functions construct services inline per call (`DocumentService(session, get_storage(), get_settings())`, etc.). Two process-wide singletons via `st.cache_resource`: `ProcessingJobRunner` (app/ui/processing.py:26-28) and `ExtractionJobRunner` (app/ui/extraction.py:42-44). Both functions are named `get_job_runner`.
- Logging: root `basicConfig` once (app/logging_config.py:6-11), stderr only, no file/rotation/redaction.
- Version: `__version__ = "0.1.0"` (app/__init__.py:1).

## 2. UI inventory

Navigation: horizontal radio of 8 screens, only the chosen one runs (app/main.py:25-34, 60; app/ui/navigation.py:12, 39-44). `goto()` sets `_goto_screen`, `selected_document_id`, `selected_node_id`, `selected_passage_id`, `_selection_changed`, then `st.rerun()` (navigation.py:22-36). Header on every run: title, version, live DB check showing the server version string (main.py:37-45).

session_state keys: `screen`, `_goto_screen`, `selected_document_id`, `selected_node_id`, `selected_passage_id`, `_selection_changed`, `selector_book<key>`, `selector_document<key>`, `library_book`, `library_document_<book>`, `library_confirm_delete_<doc>`, `upload_started_document`, `processing_document`, `equations_document`, `structure_flash`, `structure_expanded_<doc>`, `structure_selected_<doc>`, `structure_severity`, `passages_chapter_<doc>`, `passages_section_<doc>`, `_passages_scope`, `extraction_run_id`, `extraction_model/scope/categories/limit/context/force/relationships`, `knowledge_type/validation/review/run/search/attention/page/unit`, `knowledge_filter_signature`, `knowledge_flash`.

Polling: `st.fragment(run_every=…)` while active — Library 3 s (library.py:22, 38), Processing 2 s (processing.py:22, 80), Equations 2 s (equations.py:21, 88), Extraction 2 s (extraction.py:29, 265). Each fragment reruns the whole page when the run stops being active.

| UI control | file:line | backend call | effect | works end-to-end? (from code) |
|---|---|---|---|---|
| Screen radio | navigation.py:44 | none | switches screen | yes |
| **Library** table | library.py:54-74 | LibraryService.list_books | read | yes |
| "Go to Upload" | library.py:50-51 | goto | nav | yes |
| "Select a book" selectbox | library.py:84-90 | none | selection | yes |
| document radio | library.py:122-129 | none | writes selected_document_id | yes |
| "Open structure" / "Open passages" | library.py:184-187 | goto | nav | yes |
| "Detect structure" (completed, no passages) | library.py:190-194 | goto("Structure") only | nav; does not detect | label misleading, works as nav |
| "Start processing" / "Retry processing" | library.py:196-203 | ProcessingJobRunner.submit → ProcessingPipeline.start | run row pending, document pending, queued | yes; **not offered for stuck pending/processing documents** |
| "Processing details" | library.py:204-205 | goto | nav | yes |
| "Delete" → "Yes, delete" / "Cancel" | library.py:209-229 | DocumentService.delete_document | deletes document (+book if last), cascades, files | yes, with confirmation; disabled while status pending/processing (215) |
| **Upload** form (file, 8 metadata fields, checkbox, "Upload") | upload.py:48-68 | DocumentService.upload; optional runner.submit | book+document rows, file stored | yes |
| "Follow progress in the Library" | upload.py:86-88 | goto | nav | yes |
| **Structure** book/document selectors | selection.py:57-75 | none | selection | yes |
| "Detect structure" / "Detect structure again" | structure.py:138-139 | StructureService.detect_structure (synchronous, in the script thread) | **replaces nodes, paragraphs, passages** | works; **no confirmation**, no warning about knowledge links |
| Passage settings + "Regenerate passages" | structure.py:151-183 | StructureService.regenerate_passages | **replaces passages** | works; **no confirmation** |
| "Expand all" / "Collapse all" / toggles / node buttons / child buttons | structure.py:271-295, 349-355 | none | session state | yes |
| "View passages of this section" | structure.py:340-341 | goto | nav | yes |
| "Include subsections" ×2, pagers | structure.py:372, 395, 361-367 | list_paragraphs / list_passages | read | yes |
| Warnings severity multiselect | structure.py:499 | none | filter | yes |
| **Passages** chapter/section selectboxes, include checkbox, pager | passages.py:132-159, 190 | list_passages | read | yes |
| "Open", "◀ Previous", "Next ▶", "Back to the list", "Show in structure" | passages.py:206-239 | get_passage / passage_context / goto | read / nav | yes |
| **Processing** "Select a document" | processing.py:64-73 | none | selection | **defective: a user's change is reverted (E-02)** |
| "Start processing" / "Retry processing" | processing.py:122-123, 167-168 | runner.submit | as Library | yes |
| Preview page, PDF page, "Show original text" | processing.py:255-272 | count_blocks / list_blocks | read | yes |
| **Equations** "Select a document" | equations.py:78-83 | none | selection (own key; not shared with other screens) | yes |
| "Extract equations" / "Re-extract equations" | equations.py:162-164 | runner.submit_equations → retry_equations | re-parses file, replaces equations and crops | works; no confirmation; stale logic wrong (E-05) |
| Type / Validation / Page filters, pager | equations.py:205-223 | count_equations / list_equations / read_crop | read | yes |
| **Extraction** Model selectbox, "Test model connection" | extraction.py:101-112, 164-176 | KnowledgeExtractionService.test_model | one LLM call | yes (network) |
| Scope radio, chapter/section select, categories, options (limit, context, force, relationships) | extraction.py:118-142 | service.plan | read | yes |
| "Start extraction" | extraction.py:156-161, 240-252 | ExtractionJobRunner.start → create_run, queued | run + passage records, then LLM calls and units | yes |
| "Cancel extraction" | extraction.py:322-325 | cancel_run | status cancelled | yes for a running run; **not honoured for a queued one (E-08)** |
| "Resume extraction" | extraction.py:327-334 | ExtractionJobRunner.resume | queues execute_run | yes; no takeover option; double-queue possible (E-09) |
| "Browse and review the extracted knowledge" | extraction.py:284-285 | goto | nav | yes |
| **Knowledge** selectors, "Go to Extraction" | knowledge.py:33, 53-54 | goto | nav | yes |
| Filters: Category, Validation, Review, Extraction run, search, "Only uncertain or unvalidated", Page | knowledge.py:124-150, 164 | KnowledgeService.list_units | read | yes |
| "Open a unit" selectbox | knowledge.py:187 | KnowledgeService.detail | read | yes |
| "Verify sources" | knowledge.py:353-364 | ProvenanceService.verify_unit | updates link verification, source_status, flags | yes |
| "Resolve" (per open unit flag) | knowledge.py:336-339 | KnowledgeService.resolve_flag (fixed note) | flag resolved | yes; no error handling; no dismiss; unit flags only |
| Note + "Approve" / "Reject" / "Needs changes" / "Reset" | knowledge.py:454-466 | KnowledgeService.review → set_review | review_status + metadata.review overwritten | yes |

Dead/stubbed/disconnected: no dead buttons found. Backend capabilities with no UI: flag dismiss (review_flag_service.py:138-149), relationship review status (relationship_service.py:186-195), resume takeover / redo_completed (extraction_job_runner.py:59; knowledge_extraction_service.py:437-452), listing flags of attempts/relationships, manual relationships (origin "manual"), `equation_reconstructions` (README.md:462 says nothing writes to it).

Stale data / state notes:
- Library and selectors reload from the DB on every run; no `st.cache_data` anywhere (grep), so no cache staleness.
- Structure actions run synchronously inside the script run under a spinner (structure.py:119-132); a large book blocks that session.
- Flash messages via `structure_flash` / `knowledge_flash` survive the rerun (structure.py:72-74; knowledge.py:236-238).

## 3. Processing pipeline

Stage enum `ProcessingStage` (database/models/processing.py:25-44), in order: `document_registration`, `parsing`, `ocr`, `normalizing`, `text_extraction`, `equation_extraction`, `structural_detection`, `paragraph_identification`, `passage_segmentation`, `persistence`, `validation`, `completed`.
Run status `ProcessingRunStatus`: `pending`, `processing`, `completed`, `failed` (18-22). Document status `ProcessingStatus`: `uploaded`, `pending`, `processing`, `completed`, `failed` (database/models/document.py:20-25). Equation status: `not_started`, `processing`, `completed`, `completed_with_warnings`, `failed`, `unavailable` (processing.py:59-67).

- Orchestrator: `ProcessingPipeline.start` / `execute` (pipeline_service.py:127-203). Text stages delegated to `DocumentProcessingService.execute(finalize=False)` (document_processing_service.py:173-222); structure stages to `StructureService.detect_structure` with an `on_stage` callback (pipeline_service.py:306-308); validation by `IntegrityValidator` (319-336); completion only in `_complete` (338-352).
- Per-stage tracking: `run.stage` plus `stage_results` JSONB `{stage: {status, started_at, finished_at, …}}` written by `_enter` / `_finish_stage`, each committed (219-246). Parse progress (`progress_current/total`) throttled to 0.5 s (document_processing_service.py:320-340).
- Failure recording: `_fail` sets run failed + stage, user message (≤2000 chars), a `processing_errors` row with stage, attempt, type, details and a 6000-char traceback; document → failed (pipeline_service.py:356-402). Text-stage failures use `_record_failure` (document_processing_service.py:394-419). UI shows message and error entries with the traceback removed (processing.py:150-162).
- Retry/resume: `start` resumes the same run (retry_count+1) when the document is failed, the latest run is failed, `text_completed_at` is set, its stage is in `RESUMABLE_STAGES` and blocks exist (pipeline_service.py:145-158, 406-414; processing.py:49-56). Otherwise a new run. Only validation failed → structure reused (296-298).
- Re-processing deletes/recreates: blocks replaced in one transaction (processing_repository.py:121-130), equations replaced (171-182) with crop files swapped (document_processing_service.py:528-531), structure nodes/paragraphs and passages replaced (structure_repository.py:71, 121). A completed document cannot be reprocessed (document_processing_service.py:228-229).
- Duplicate concurrent runs: `SELECT … FOR UPDATE` on the document row at start (processing_repository.py:26-28), then status check (document_processing_service.py:230-233); `execute` refuses a run that is not pending (pipeline_service.py:172-173). One worker thread serialises execution.
- Staleness: `_is_stale` compares `started_at or created_at` to `PROCESSING_STALE_MINUTES` (document_processing_service.py:237-239), not `updated_at`. See E-04.

## 4. Background jobs

- `ProcessingJobRunner`: `ThreadPoolExecutor(max_workers=1, thread_name_prefix="processing")` in the Streamlit process (job_runner.py:44). `submit` validates and writes the pending run in the caller's thread, then queues `_run` (56-61). `submit_equations` validates then queues without writing state (65-77). Each job opens its own session (79-91); exceptions are logged, never re-raised.
- `ExtractionJobRunner`: same design, separate single worker (extraction_job_runner.py:37). `start` creates the run in the caller's thread (51-57); `resume` only checks, writes nothing, queues (59-69).
- No queue persistence, no process pool, no broker. Queue contents are lost on restart.
- Lifecycle vs reruns: runners are `st.cache_resource` singletons, so they survive reruns and are shared by all browser sessions. They die with the server process.
- Orphans after a crash: no startup sweep exists (no code calls `_abandon` except `start`/`_check_startable`: pipeline_service.py:138-143; document_processing_service.py:230-235). Processing rows are recovered lazily only when a user presses Start after the stale window. Extraction runs: a `processing` run older than 15 min stops blocking new runs in the service (knowledge_extraction_service.py:71, 361; extraction_repository.py:231-244) but the UI still treats it as active (E-07).
- Cancellation: processing — none. Extraction — `cancel` flips the row to `cancelled` (extraction_repository.py:221-229); the worker re-reads status before each passage, category and relationship step (knowledge_extraction_service.py:532, 541, 548). An in-flight LLM call is not interrupted.
- Progress: DB-backed, read by polling fragments.
- Thread safety: sessions are never shared across threads (one per job, one per UI call); the engine is shared, which is safe. `get_settings()` is an immutable cached object.

## 5. Human verification

Review status enum (exact): `unreviewed`, `approved`, `rejected`, `needs_changes` (database/models/knowledge.py:33; app/knowledge/types.py:44-49). UI offers every transition from any state: Approve, Reject, Needs changes, Reset (knowledge.py:455). No transition rules in the service beyond membership (knowledge_service.py:269-277).

| Capability | Status | Evidence |
|---|---|---|
| (a) See unit next to source evidence | Yes (stacked on one page, not side by side): quote, quote-found check, passage text in an expander with the quote bolded | knowledge.py:255-260, 379-398; knowledge_service.py:212-236 |
| (b) Navigate to the page | No. Page numbers are text only; no link to the Passages screen, no page image | knowledge.py:242-243, 380; README.md:706 |
| (c) Edit a unit | Not found (no UI control, no service method) | knowledge_service.py (whole file) |
| (d) Approve | Yes | knowledge.py:455-466 |
| (e) Reject | Yes | same |
| (f) Flag for investigation | Partial: "Needs changes" status only. A person cannot raise a review flag; `raised_by` allows `'human'` in the constraint but no code path creates one | knowledge.py:455; database/models/knowledge.py:635; review_flag_service.py:76-125 |
| (g) Comment | One optional note per unit, overwritten on each decision. Flag resolution note is hard-coded | knowledge_repository.py:127-135; knowledge.py:338, 454 |
| (h) Review history | Not found. `metadata["review"]` holds only the latest `{status, note, at}`; Reset without a note deletes it | knowledge_repository.py:129-134 |
| (i) Who / when | Who: not found (no user concept). When: stored as ISO string, displayed only when a note exists | knowledge_repository.py:131; knowledge.py:252-253 |
| Original LLM output preserved on edit | Not applicable (no edit). Raw responses are said to be kept on executions/attempts (README.md:433) — not verified by me | INFERRED |
| Bulk review | Not found | — |
| Relationship review | Display only; `set_review_status` exists but no UI calls it | knowledge.py:306-325; relationship_service.py:186-195 |

Review flags: rows in `review_flags`, one target each (unit, attempt or relationship), 17 codes (app/knowledge/types.py:156-176), severity info/warning/error, status open/resolved/dismissed (179-190). Created by system checks and the model's own uncertainty during extraction and by source verification (knowledge_extraction_service.py:683-752; relationship_service.py:144-156). De-duplicated per target+code+key (review_flag_service.py:103-105). Resolved by the user's "Resolve" button (unit flags only) or automatically by `resolve_missing` on re-verification (151-164) and when a suggested relationship gains evidence (relationship_service.py:137-138).

Quality views: Knowledge summary metrics (knowledge.py:69-75) and the "Overview" expander (88-120). No separate dashboard page; evaluation metrics exist only as CLI reports.

## 6. Retrieval / presentation

- Browse: Structure, Passages, Equations, Knowledge screens.
- Filter: category, validation, review status, run, uncertain-only (knowledge_repository.py:40-57).
- Search: `ILIKE '%term%'` on `title` and `content`, wildcards escaped (knowledge_repository.py:54-56). No full-text search, no vector search.
- Embeddings: none. pgvector extension is enabled only (database/init/01-pgvector.sql:1; migration comment 20261107_…:23); `pgvector` in requirements.txt:10 is unused by app code (grep).
- Export: not found (no `download_button`, CSV or JSON export in app/ui or app/services). Evaluation tools write report files only.

## 7. README claims vs code

| Claim (README line) | Status | Evidence |
|---|---|---|
| Upload PDF/EPUB/DOCX, content check, SHA-256 duplicate rejection (13, 129-134) | Verified by code reading | document_service.py:68-133; file_validation.py:106-129 |
| One pipeline with the 12 stages (153-156) | Verified | processing.py:25-44; pipeline_service.py |
| Live stage tracking, failure reporting, retry (14, 122-126) | Verified | library.py:38; processing.py:80, 141-168 |
| "Press Retry processing" in Library after failure (126) | Verified for `failed`; not for stuck `processing` | library.py:195-203 |
| Resume same run without re-parsing (172) | Verified | pipeline_service.py:145-158 |
| Interrupted run retriable after PROCESSING_STALE_MINUTES (173, 641) | Partial: only from the Processing screen; Library offers nothing | processing.py:118-123; library.py:183-203 |
| Completed document cannot be reprocessed (174) | Verified | document_processing_service.py:228-229 |
| Library delete with book removal (110) | Verified | document_service.py:135-178 |
| "The book, document and section you choose are remembered" (117) | Partial: Equations screen uses its own key | equations.py:78-84 |
| Structure explorer, passage settings, regenerate (256-260) | Verified | structure.py |
| Passage viewer with prev/next and trace (113) | Verified | passages.py:214-248 |
| Equations tab: rendered, LaTeX, source, crop, re-extract (196) | Verified | equations.py:231-275 |
| "Equations — review the equations" (115) | Partial: read-only, no review action | equations.py |
| "There is no knowledge browser, search or relationship extraction yet" (314) | Outdated; contradicted by 418, 460 and the code | knowledge.py; relationship_service.py |
| Extraction screen: model, scope, categories, plan, progress, cancel, resume (416) | Verified | extraction.py |
| "One extraction per book runs at a time" (412) | Verified (check without a lock) | knowledge_extraction_service.py:361-362 |
| Knowledge screen counts, filters, search, paged list (418) | Verified | knowledge.py:69-188 |
| "paged list in reading order" (418) | Partial: ordered by page_start, type, title; unpaged formats sort alphabetically | knowledge_repository.py:60-62 |
| Approve / Reject / Needs changes / Reset with optional note in metadata (418) | Verified | knowledge.py:451-466; knowledge_repository.py:127-135 |
| Verify sources button (458) | Verified | knowledge.py:353-364 |
| Flags resolved by "Resolve" or automatically (464) | Verified for unit flags; attempt/relationship flags have no UI | knowledge.py:328-339; knowledge_service.py:253 |
| "not taken over unless … or you confirm" (466) | Partial: no confirm/takeover control in the UI | extraction.py:327-334 |
| Knowledge Overview opens when something failed (518) | Verified | knowledge.py:92 |
| "Screens only call services … only repositories talk to the database" (531, 695) | Partial | knowledge.py:10, 46; extraction.py:12, 74, 374; library_service.py:68-129; pipeline_service.py:416-422 |
| No task queue; one background thread (20, 700) | Verified (two single-worker executors) | job_runner.py:44; extraction_job_runner.py:37 |
| Embeddings, semantic search, RAG not implemented (702) | Verified (absent) | grep |
| API keys only in environment (363) | Not verified by me (provider code out of scope); config file has only `api_key_env` names | config/llm_models.json |
| Tables list at step 5 (100) | Outdated (omits Phase 2 tables) | README.md:100 vs 550-552 |

## 8. Security findings (evidence only)

- Authentication / authorisation: none. No login, user, role or secret check in app/main.py, app/ui, app/services (grep for auth/login/password/st.user returned nothing relevant). Every screen and action is available to any client that reaches the port. `.streamlit/config.toml` sets only `maxUploadSize` (1-4); no `server.address`. Streamlit listening on all interfaces by default is INFERRED.
- Multi-user isolation: none. No owner column; job runners and data are shared by all sessions.
- File upload: extension, declared MIME and content sniffing (file_validation.py:66-129); size enforced while hashing (88-103); stored under a server-generated UUID key (document_service.py:80-82; storage_service.py:18-20). Original filename sanitised and kept only in the DB (file_validation.py:54-63).
- Path traversal: `LocalStorage._resolve` rejects absolute keys, backslashes, NUL and anything resolving outside the root (storage_service.py:43-49). Crop images are read through the same guard (document_processing_service.py:683-689).
- Unsafe HTML: one occurrence, `st.markdown(_TOC_STYLE, unsafe_allow_html=True)` with a constant stylesheet, no user content (structure.py:38-47, 277). No `components.html` / `st.html`. No XSS path found.
- Markdown rendering of untrusted text (not HTML): book passage text, LLM strings, flag messages, quotes, error and issue messages and user-entered book metadata are passed to `st.markdown`/`st.write` (knowledge.py:211, 213, 303, 335, 386, 398, 428; processing.py:161, 200, 216-218; equations.py:196, 266, 269; library.py:96-109). Consequences: Markdown/`$…$` in source text changes what a reviewer sees; Markdown images/links in book or model text are rendered (remote image fetch is INFERRED). Passages and Structure screens use `st.text` (passages.py:247; structure.py:390, 419).
- LaTeX: Phase 1 equations rendered with `st.latex` only when not `invalid` (equations.py:241-244); README.md:204 says unsafe commands are rejected (validator not in my scope). Knowledge screen renders the model's `latex` field with `st.latex` without that gate (knowledge.py:202-207).
- SQL: ORM/Core expressions throughout my scope. f-string SQL only in developer tools/tests with identifiers from the configured URL, not user input (tools/check_migrations_on_copy.py:55-75; tools/benchmark_extraction.py:60, 239; tests/conftest.py:58, 114).
- Secrets: `.env` git-ignored (.gitignore:5); `.env.example` has only the placeholder `change-me` (3, 111) and empty key names (99-106). Regex scan of tracked files for common key formats (OpenAI/AWS/GitHub/Slack/private keys) found nothing; docs/ and evaluation/ contain no account ids, profile names or paths (grep). `database_url` and `structure_llm_api_key` are `SecretStr` (config.py:20, 72).
- docker-compose: Postgres published as `"${POSTGRES_PORT:-5432}:5432"`, i.e. on all host interfaces (docker-compose.yml:9-10); password must be set (8).
- Logging of content: filenames, hashes and book titles at INFO (document_service.py:124-127; book_service.py:40); heading text at INFO (app/structure/llm.py:282); flag messages containing unit titles at INFO (review_flag_service.py:124). No passage bodies or prompts logged in the files I read. Tracebacks stored in `processing_errors.details` (pipeline_service.py:387) are hidden from the UI (processing.py:155).
- Information shown to every visitor: DB server version in the header (main.py:41-43); Bedrock discovery error text (extraction.py:95-96).
- Hygiene: tracked `Book2Brain.code-workspace` references an unrelated local folder (line 6; .gitignore:15-16).

## 9. Findings

| ID | Pri | Category | Status | file:line | What is wrong | Why it matters |
|---|---|---|---|---|---|---|
| E-01 | P1 | Security | CONFIRMED (no auth); bind address INFERRED | app/main.py:25-60; .streamlit/config.toml:1-4 | No authentication or authorisation; all destructive and paid actions open | Anyone reaching port 8501 can delete books, upload files, start LLM runs |
| E-02 | P1 | UI defect | CONFIRMED by reading, not executed | app/ui/processing.py:64-66, 73 | The selectbox value is overwritten with the previous `selected_document_id` before the widget is created | A user cannot switch documents on the Processing screen; only "Processing details" from the Library gets there |
| E-03 | P1 | Data integrity | CONFIRMED | app/ui/structure.py:138-144, 168-183; app/repositories/structure_repository.py:71, 121; database/models/knowledge.py:417, 543 | Re-detect / regenerate delete passages with no confirmation and no check for stored knowledge or a running extraction; unit→passage and relationship→passage links cascade away | One click removes the evidence links reviewers rely on; only the snapshot excerpt remains |
| E-04 | P1 | Reliability | CONFIRMED | app/services/document_processing_service.py:237-239; app/services/pipeline_service.py:138-143; app/ui/processing.py:78, 86, 102-103, 118-123 | Staleness is measured from `started_at`, not last update; a run longer than the limit is shown as "not processed" with a Start button, and Start marks the live run failed and re-queues | Long books (OCR, formulas) can be abandoned while still running; status flaps and work repeats |
| E-05 | P2 | Defect | CONFIRMED | app/services/document_processing_service.py:501-503, 479; app/ui/equations.py:91-93, 129-131; app/services/job_runner.py:75 | Equation staleness uses the run's `completed_at`; re-extraction on a document finished more than the limit ago is "stale" at once | No polling, a false "looks interrupted" warning, and the duplicate-run guard is bypassed |
| E-06 | P2 | Reliability | CONFIRMED | app/services/job_runner.py:44, 60; app/services/library_service.py:44-46; app/ui/library.py:35-38, 183-203, 215 | In-memory queue, no startup recovery; Library treats a stuck row as active forever | After a restart a document shows "Processing", polls every 3 s, has no retry and cannot be deleted for 120 min, then only via the Processing screen |
| E-07 | P2 | Reliability | CONFIRMED | app/services/knowledge_extraction_service.py:861, 866; app/ui/extraction.py:81, 154-159, 265, 327-329 | An orphaned `processing` extraction run stays "active" in the UI: Start disabled, Resume hidden, takeover never passed | User must discover Cancel then Resume; README describes a simpler recovery |
| E-08 | P2 | Defect | CONFIRMED | app/services/knowledge_extraction_service.py:72, 493-505; app/services/extraction_job_runner.py:56, 71-76 | `cancelled` is a startable status, so a queued run cancelled before the worker reaches it is executed anyway | Cancelled runs can still spend model calls |
| E-09 | P2 | Race | INFERRED | app/services/extraction_job_runner.py:59-69; app/services/job_runner.py:65-77 | Resume and equation re-extraction queue work without changing DB state first | A double click queues the job twice; failed passages or a whole equation pass run again |
| E-10 | P2 | Review gap | CONFIRMED | app/repositories/knowledge_repository.py:127-135; app/ui/knowledge.py:252-253, 451-466 | Review keeps only the latest status/note/time in JSON; no reviewer, no history, no edit; timestamp shown only with a note | No audit trail for human verification |
| E-11 | P2 | Review gap | CONFIRMED | app/services/knowledge_service.py:202, 253; app/ui/knowledge.py:328-339; app/services/relationship_service.py:186-195 | Flags on attempts and relationships are counted but cannot be listed or resolved; relationship review status and flag dismiss have no UI | Open-flag counts cannot be brought to zero from the app |
| E-12 | P2 | Fidelity / security | CONFIRMED (rendering path); remote fetch INFERRED | app/ui/knowledge.py:211, 213, 303, 386, 394-398 | Source passages and model text are rendered as Markdown; quote highlighting injects `**` into the text | Reviewers may see altered source text; book/model Markdown links and images are rendered |
| E-13 | P2 | Correctness | CONFIRMED | app/services/knowledge_service.py:187-203; app/ui/knowledge.py:39, 91 | Overview numbers are per book while the screen is per document; failed-extraction count is capped at 20 but shown as the total | Misleading quality figures for multi-edition books and large failures |
| E-14 | P2 | Security | CONFIRMED | docker-compose.yml:9-10; .env.example:3, 111 | Postgres published on all interfaces; example password `change-me` | Database reachable from the network if the placeholder is kept |
| E-15 | P2 | Maintainability | CONFIRMED | requirements.txt:1, 7-13; app/ui/library.py:38, 72; app/ui/extraction.py:191 | Core dependencies unpinned while the UI uses recent Streamlit APIs and Python 3.12-only syntax | Fresh installs can break or behave differently (installed here: streamlit 1.67.0) |
| E-16 | P3 | Defect | CONFIRMED | app/services/pipeline_service.py:178, 185-191; database/models/processing.py:49-56 | Resuming a run that stopped in `equation_extraction` skips equations | Equation status can stay `processing` until re-extracted by hand |
| E-17 | P3 | Correctness | CONFIRMED | app/services/pipeline_service.py:160-164; app/ui/processing.py:163-164 | A new run's `retry_count` is set to the number of prior runs, but is displayed as retries "of this run" | Misleading attempt counts |
| E-18 | P3 | Robustness | CONFIRMED | app/ui/processing.py:77; app/ui/equations.py:86; app/ui/knowledge.py:336-339; app/ui/extraction.py:322-325, 345-348, 372-375 | DB/service calls outside try/except | A deleted document or DB hiccup shows a raw Streamlit traceback |
| E-19 | P3 | Documentation | CONFIRMED | README.md:100, 117, 314, 466, 531 | Outdated or overstated statements (see section 7) | Readers get a wrong picture of features |
| E-20 | P3 | Concurrency | INFERRED | app/services/document_service.py:144-153 | Delete has no row lock and no check for a running knowledge extraction of the book | Deleting mid-extraction can fail the worker |
| E-21 | P3 | Correctness | CONFIRMED | app/repositories/knowledge_repository.py:60-62 | "Reading order" is page then type/title | EPUB/DOCX units list alphabetically |
| E-22 | P3 | Correctness | CONFIRMED | app/services/pipeline_service.py:292-294 | `equation_extraction` stage recorded "completed" whatever the equation status | Stage list can hide an equation failure (the extra field shows it) |
| E-23 | P3 | Hygiene | CONFIRMED | Book2Brain.code-workspace:6 | Tracked workspace file points at an unrelated local folder | Noise / minor information leak |

Optional enhancements (not defects): unit editing with preserved original; reviewer identity and history table; link from a unit to the Passages screen; export; full-text or vector search; startup sweep for orphaned runs; heartbeat-based staleness; confirmation dialogs for destructive rebuilds; bulk review.

## 10. Tests (UI / pipeline)

- UI tests use Streamlit `AppTest` against the real test database with a fake or synchronous runner (tests/ui_helpers.py:22-75; tests/test_ui_flows.py:31; tests/test_extraction_ui.py:19). They assert rendered text, metrics, button presence and DB side effects (e.g. tests/test_knowledge_ui.py:98-114).
- Pipeline tests cover each failure stage, resume, idempotency, editions (tests/test_pipeline.py:102-513); processing service tests cover double start, execute-twice, stale recovery, job runner (tests/test_processing_service.py:453-659); extraction resume/cancel/interrupt (tests/test_resumable_processing.py:74-321).
- Safety: tests refuse a DB without `_test` and patch `get_engine` to fail if the app DB is touched (tests/conftest.py:41-46, 81-89).
- Gaps: no test changes the Processing selectbox (grep `processing_document` in tests: none) — E-02 is untested; no test for a live run older than the stale limit (E-04) or for equation staleness (E-05); no test cancels a queued run (E-08); no UI test of re-detect/regenerate with stored knowledge beyond the snapshot display (tests/test_day4_ui.py:72); polling fragments are not exercised; no two-session concurrency test for `create_run`; the end-to-end test is skipped without Docling models (tests/test_end_to_end.py:5); no security tests (there is nothing to test).

## 11. Done well — keep

- Row lock + status check at start; refusal to execute a non-pending run (processing_repository.py:26-28; pipeline_service.py:172-173).
- Replace-in-one-transaction for blocks, equations, structure, passages (processing_repository.py:121-130, 171-182; structure_service.py:196-209).
- Completion only after validation (pipeline_service.py:338-352); failures always recorded with stage and attempt (356-402).
- Upload validation, hashing, UUID storage keys, traversal guard, rollback + file cleanup on failure (document_service.py:85-123; storage_service.py:43-49).
- `SecretStr` for the DB URL; connection error shown without the password (database/connection.py:57-61).
- Delete confirmation in the Library (library.py:209-229).
- Wildcard-escaped search (knowledge_repository.py:55).
- Flag de-duplication and source snapshots that survive passage regeneration (review_flag_service.py:103-105; database/models/knowledge.py:325-327).
- Test-database guard (tests/conftest.py:41-46, 81-89).
- README "Known limitations" is candid about missing search, embeddings and review workflow (README.md:697-713).
