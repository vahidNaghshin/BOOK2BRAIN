# Audit F — test suite, evaluation framework, benchmark/eval tools, docs/phase2

Read-only audit. Nothing in the repo was modified. pytest was NOT run; all test counts below are static
(AST) lower bounds: `parametrize` over a literal list is expanded, `parametrize` over a variable counts as 1
(marked `+`). Scripts used: `f_scan.py`, `f_metrics_toy.py` in this directory.

Evidence labels: CONFIRMED = read in code / reproduced on toy input; INFERRED = deduced, not executed;
UNKNOWN = cannot be decided without running the suite or the database.

---------------------------------------------------------------------------------------------------

## 1. Test infrastructure

### Database
* `tests/conftest.py:35-46` `derive_test_url()`: uses `TEST_DATABASE_URL` if set, else the application URL from
  `get_settings()` (i.e. `.env`) with the database name + `_test`. Refuses any name without `_test` (41-45).
* `conftest.py:49-66` creates the database on the developer's PostgreSQL server (needs CREATE DATABASE via the
  `postgres` maintenance DB); `conftest.py:92-97` runs the real Alembic migrations to head once per session.
* Isolation: NOT transaction rollback. `conftest.py:107-114`: each test gets a plain `Session`; teardown does
  `rollback()`, `close()`, then `TRUNCATE <18 tables> CASCADE` (list at 27-32). Four newer tables
  (`extraction_passage_records`, `review_flags`, `equation_sources`, `equation_reconstructions`) are not in the list
  and are only emptied through `CASCADE` (INFERRED: works because each has an FK to a listed table).
* Guard: `conftest.py:79-89` autouse fixture replaces `database.connection.get_engine` with a function that raises.
  `get_engine` is only looked up as a module global inside `database/connection.py:25-54`, so the guard is effective.
* Migration tests use two more databases: `<db>_test_migrations` (`tests/test_migrations.py:27-35`) and
  `<db>_test_migrations_day4` (`tests/test_day4_migration.py:21-28`); both start with `alembic downgrade base`.
  None of the three databases is ever dropped.
* DEFECT: when `TEST_DATABASE_URL` is set, `derive_test_url(suffix)` ignores the suffix (`conftest.py:37-40`), so the
  migration fixtures run `downgrade base` on the *shared* test database while the session-scoped `engine` fixture
  believes it is at head. (CONFIRMED by reading; effect on the suite UNKNOWN without running.)

### Files / storage
* `conftest.py:117-124` `settings`: `storage_root=tmp_path/"storage"`, `_env_file=None`. Overrides in
  `test_end_to_end.py:33-41`, `test_ui_flows.py:23-28` also use `tmp_path`.
* `tests/test_structure_sample_book.py:28-30` reads the developer's first PDF under `storage/original/*/*.pdf`
  (read only; excerpt written to a pytest temp dir, 38-44).
* `tests/test_extraction_config.py:132-136` reads the real `config/llm_models.json`.
* `tests/test_evaluation_runner.py:369-376` reads the real `evaluation/datasets/*.json`; report output goes to
  `tmp_path` (345-355). No test writes under the repo (INFERRED from reading; `__pycache__` aside).
* Conclusion: running the suite cannot modify the application database or `storage/`. It does create up to three
  extra databases on the same server and needs `.env` (or `TEST_DATABASE_URL`) to resolve the URL.

### External requirements
| Need | Where |
|---|---|
| PostgreSQL with pgvector, CREATE DATABASE rights | 41 of 67 files (every file using `session`/`engine`/`test_database_url`); `test_migrations.py:37-43` asserts the `vector` extension |
| Docling layout models (downloaded on first use => network once) | `docling_ready` fixture `conftest.py:142-160`: `test_pdf_parser.py` (23 tests), `test_equation_pdf.py:204-234` (2), `test_pipeline_ocr.py` (3), `test_processing_service.py` (4), `test_end_to_end.py` (1), `test_structure_sample_book.py` (7). Skipped, not failed, when unavailable |
| Tesseract | 3 tests: `test_ocr_service.py:140`, `test_pdf_parser.py:431-437`, `test_pipeline_ocr.py:86` (skipif) |
| Sample book >= 70 pages in `storage/original` | `test_structure_sample_book.py` (7 tests, skipped otherwise: 37, 41, 54) |
| LLM / AWS / network | none. Transports are injected fakes (`tests/extraction_helpers.py:53-68`, `extraction_db_helpers.py:126-145`, `test_extraction_providers.py:29-38`, boto client stand-ins 154-161) |
| matplotlib, botocore, python-docx, ebooklib, pymupdf, PIL | imported by factories / provider tests |

### Markers and skips
`pytest.ini`: markers `ocr`, `sample_book`; `addopts = -ra`; no `--strict-markers`, no timeout plugin, no coverage
configuration, no `xfail` anywhere. Skips: the 9 sites listed above only.

---------------------------------------------------------------------------------------------------

## 2. Per-file table (67 files, 1104 test functions, >= 1376 static cases)

Type key: U = pure unit, P = real parser integration (no DB), M = DB model/constraint/migration,
S = service integration on the test DB with scripted model / stub parser, UI = Streamlit AppTest, E2E.

| File | Type | Component | Cases | What is asserted | Faked | External | Concerns |
|---|---|---|---|---|---|---|---|
| test_context_preparation.py | S | `ContextPreparer`, passage repository | 9 | neighbouring passages, trimming, prompt context | none (DB rows hand-built) | PG | passages are synthetic one-liners |
| test_day4_migration.py | M | Day 4 Alembic migration | 3 | back-fill, schema, downgrade keeps old data | raw SQL seed | PG (own DB) | downgrade tested for one revision range only; see TEST_DATABASE_URL defect |
| test_day4_models.py | M | execution/attempt/flag/equation-source constraints | 12 | CHECK/unique constraints reject bad values | scripted LLM | PG | two tests assert only through a helper (`update`) |
| test_day4_ui.py | UI | Knowledge + Extraction screens (Day 4 parts) | 8 | source check, flags resolve, equation panel, resume panel | scripted LLM, SyncRunner | PG | imports helpers from other test modules (`tests.test_extraction_ui`, `tests.test_knowledge_ui`) |
| test_day5_equation_provenance.py | S | `EquationService` capture binding | 9 | capture bound to the cited passage's equation; `source_outside_target` flag | scripted LLM | PG | regression tests for a real defect; good |
| test_day5_integration.py | E2E | upload -> real DOCX parse -> structure -> passages -> extraction -> KnowledgeService | 5 | counts by type, provenance, snapshots, resume, force, Phase 1 unchanged | LLM only | PG | DOCX only (no PDF/Docling); model answers are trivially valid |
| test_day5_integrity.py | M | FK delete rules (36 FKs / 11 tables), cascades | 4 | exact ondelete map; delete document/book/run effects | scripted LLM | PG | strong; imports fixtures from `test_day5_integration` |
| test_day5_models.py | M/S | pipeline stage enum, run bookkeeping, stale-run resume | 8 | constraints, library read model, stale run resumed | StubParser | PG | mixes concerns |
| test_day5_tools.py | S | `tools.benchmark_extraction`, `check_migrations_on_copy.fingerprint` | 2 | benchmark book runs; fingerprint changes | scripted model from the tool | PG | `main()` of both tools, `create_copy`, `drop_copy`, downgrade loop untested |
| test_delete_document.py | S | `DocumentService.delete_document` | 6 | book removed with last doc, crops removed, refused while processing | none | PG | no Phase 2 rows here (covered in day5_integrity) |
| test_docx_parser.py | U | DOCX parser on generated files | 13 | headings, lists, tables, broken zip/xml | none | – | only generated documents |
| test_end_to_end.py | E2E | Phase 1 acceptance: upload, real Docling, job runner thread, 3 screens, restart | 1 | statuses over time, structure numbers, page text vs original PDF, UI navigation | nothing but equations off | PG + Docling | 1 test; polling with 180 s deadline and `time.sleep(0.05)` (84-95); skipped offline -> no Phase 1 acceptance at all |
| test_epub_parser.py | U | EPUB parser | 19 | chapters, script/style stripped, bad zip | none | – | – |
| test_equation_capture.py | S | equation capture statuses | 35 | complete/incomplete/ambiguous/image-only, flags | scripted LLM | PG | – |
| test_equation_extractors.py | U | OMML/MathML extraction | 15 | latex from generated DOCX/EPUB | none | – | – |
| test_equation_latex.py | U | latex normaliser, validator, detector | 46 | normalised strings, statuses | none | – | – |
| test_equation_pdf.py | U + P | PDF equation pipeline | 19 | region handling with fakes; 2 real-model tests | FakeFormulaConverter, FakeMathEngine | Docling formula model for 2 | real test asserts only `E=mc^{2}` found and `>= 2` equations (229-230) |
| test_equation_processing.py | S | equation stage in document processing | 24 | persistence, crops, retries | stubs | PG | – |
| test_evaluation_metrics.py | U | `app.evaluation.metrics`, dataset validation | 31+ | every metric on hand-built cases | hand-built Observation | – | does not cover substring/empty-token behaviours or the denominator asymmetry (findings F-03..F-06) |
| test_evaluation_runner.py | S | evaluation runner, report, CLI | 17 | 100% for a reference-following script, degradation visible, book removed | scripted LLM answering FROM THE REFERENCE (`content_for`, 39-60) | PG | circular by construction (acknowledged in its docstring); `main()` live path untested |
| test_extract_knowledge_cli.py | S | `tools.extract_knowledge._run` helpers | 7 | parse_types, find_book, status/resume output | scripted LLM | PG | `main()` (registry from file, Bedrock discovery, confirmation prompt) untested |
| test_extraction_attempts.py | S | attempts, snapshots, outcomes, review flags | 40 | each attempt recorded, no credentials, flag lifecycle | scripted LLM | PG | strong |
| test_extraction_check.py | S | `app.extraction.check` | 6 | ping result, listing, dotenv precedence | fake provider | PG | – |
| test_extraction_config.py | U | `ModelRegistry`, `LlmModelConfig` | 22 | validation, overrides, real config file loads | none | – | reads real `config/llm_models.json` |
| test_extraction_job_runner.py | S | `ExtractionJobRunner` thread | 3 | run executed on worker, validation before queue, crash logged | scripted LLM | PG | no two-runs-at-once test |
| test_extraction_models.py | M | ExtractionRun constraints | 8 | bad values rejected | – | PG | thin (2 asserts + raises) |
| test_extraction_prompts_parsing.py | U | prompts, JSON parsing, validation | 32+ | prompt versions, tolerant parsing, issue codes | none | – | – |
| test_extraction_providers.py | U | OpenAI/Anthropic/Bedrock adapters, discovery | 24 | URL, headers, payload keys, usage mapping, HTTP->error mapping, Bedrock field-refusal retry | `Recorder` transport, fake boto runtime | – | payloads are hand-written minimal dicts, not recorded real responses; `urllib_transport` (providers.py:91-103) never executed; module-level "remembered refusal" cache shared between tests |
| test_extraction_service.py | U | `ExtractionService` retry/validation loop | 41+ | retries, backoff, truncation retried (160-165), auth not retried, context fitting, metadata | ScriptedProvider | – | strong; ScriptedProvider repeats its last item forever (`extraction_helpers.py:63`) |
| test_extraction_ui.py | UI | Extraction screen | 9 | model/scope widgets, plan, start, review/failed explanation | SyncRunner replaces the background runner; `_service` patched | PG | background path + polling not exercised through the UI |
| test_file_validation.py | U | extension/MIME/magic checks, filename sanitising | 32 | accept/reject tables | none | – | no archive-size / zip-bomb case |
| test_integrity.py | S | `IntegrityService` (Phase 1 validation) | 20 | one corruption per test -> one error code | StubParser | PG | good negative coverage |
| test_knowledge_extraction_pipeline.py | S | `KnowledgeExtractionService` | 49 | scopes, multi-unit, snapshots, failure isolation, duplicates, cancel, single-run lock, dry run | FunctionProvider | PG | strongest file; all passages are the same 1-sentence text (`extraction_db_helpers.py:76`) |
| test_knowledge_fingerprint.py | U | duplicate fingerprint | 8 | equal/different fingerprints | – | – | – |
| test_knowledge_models.py | M | knowledge tables | 53+ | constraints, uniqueness, round trip | – | PG | – |
| test_knowledge_schemas.py | U | Pydantic content models | 88+ | field validation per category | – | – | docs claim 132 |
| test_knowledge_service.py | S | `KnowledgeService` list/detail/review | 9 | filters, paging, review status + note | scripted LLM | PG | – |
| test_knowledge_ui.py | UI | Knowledge screen | 8 | list, detail, approve/reject, overview | scripted LLM | PG | – |
| test_library.py | S + UI | `BookService`, library page | 6 | listing order, delete confirmation | – | PG | – |
| test_migrations.py | M | Alembic chain | 6 | upgrade, models==migrations, downgrade to base, re-upgrade, data kept | – | PG (own DB, pgvector) | downgrade only checked for table presence/Phase 1 row counts |
| test_models.py | M | Phase 1 tables | 28 | constraints, cascades | – | PG | `test_isbn_is_not_unique` has no assert (intentional "does not raise") |
| test_ocr_service.py | U | OCR service | 10 | paragraphs, confidence, errors | FakeOcrEngine / monkeypatched pytesseract | Tesseract for 1 | – |
| test_passage_retrieval.py | S | `PassageRepository` scopes | 10 | order, scope membership | – | PG | – |
| test_passage_segmentation.py | U | passage generation | 38 | token bounds, overlap, page ranges | synthetic prose | – | – |
| test_pdf_parser.py | P | PDF parser | 30 | structure, pages, OCR decisions, corrupt/encrypted/zero-byte | FakeOcrEngine | Docling for 23, Tesseract for 1 | whole file's value disappears offline (skips) |
| test_pipeline.py | S | `ProcessingPipeline` stages and recovery | 19 | stage results, resume without re-parsing, no partial persistence | StubParser, monkeypatched stage failures (19 uses) | PG | parser always stubbed here |
| test_pipeline_ocr.py | S + P | pipeline with scanned PDFs | 3 | OCR text persisted with pages | FakeOcrEngine (2), real Tesseract (1) | PG + Docling (+Tesseract) | – |
| test_processing_service.py | S | `DocumentProcessingService`, `ProcessingJobRunner` | 34 | statuses, failure diagnostics, stale-run recovery, threads | StubParser; 4 tests with real parsers | PG (+Docling for 4) | thread tests use Events with 20 s timeouts (good, not sleeps) |
| test_provenance.py | S | `ProvenanceService` | 23 | quote verification, page checks, re-verification | scripted LLM | PG | – |
| test_relationship_extraction.py | S | relationship step | 35 | parsing, type matrix, evidence, resume | scripted LLM | PG | – |
| test_relationships.py | S | `RelationshipService`, type matrix | 33 | allowed/forbidden pairs, uniqueness | – | PG | – |
| test_resumable_processing.py | S | passage records, resume | 15 | what resumes, no duplicates, cancel | scripted LLM | PG | interruption = `KeyboardInterrupt` in-process; no real process kill |
| test_scan_detection.py | U | scanned-page heuristic | 9 | thresholds | – | – | – |
| test_schemas.py | U | `BookMetadata` | 18 | ISBN, year | – | – | – |
| test_storage_service.py | U | `LocalStorage` | 15 | path traversal rejected, save/delete | tmp dir | – | one no-assert test (intentional) |
| test_structure_detection.py | U | heading detector | 36 | detected trees on synthetic documents | DocBuilder | – | – |
| test_structure_llm.py | U | optional structure LLM classifier | 19 | request body, parsing, failures | monkeypatched `urllib.request.urlopen` (213-250) | – | only adapter whose real HTTP function is exercised (with a fake urlopen) |
| test_structure_models.py | M | structure tables | 20 | constraints | – | PG | – |
| test_structure_numbering.py | U | numbering parser | 57 | parse tables | – | – | – |
| test_structure_paragraphs.py | U | paragraph builder | 10 | joins, page spans | – | – | – |
| test_structure_sample_book.py | P | structure on the developer's real book | 7 | chapters/sections of a specific book | – | sample book + Docling | not reproducible elsewhere: always skipped without that file; docs say it is skipped even on the author's machine |
| test_structure_service.py | S | `StructureService` | 27 | analysis persistence, outdated detection | fake classifier | PG | imports from `tests.test_structure_llm` |
| test_structure_ui.py | U + UI | tree helpers, Structure page | 14 | expand/collapse, page labels | – | PG | – |
| test_structure_validation.py | U | structure/passage validation | 34 | issue codes | – | – | – |
| test_text_normalizer.py | U | text normaliser | 28 | hyphenation, ligatures, original kept | – | – | – |
| test_ui_flows.py | UI | library, editions, explorer, viewer, upload handler | 12 | texts/buttons present, runner called | StubParser, FakeRunner, `check_connection` patched | PG | upload tests call the private `_handle_submit` with a `FakeUpload` (245-250): `st.file_uploader` and the upload form are never rendered |
| test_upload_service.py | S | `DocumentService.upload` | 35 | validation, dedupe, rollback + file cleanup, 4-thread race (267-295) | monkeypatched storage/commit failures | PG | max size forced to 1 MB; no large-file test |

Counts by type (files / static cases): U 23 / 645 · P 3 / 56 · M 9 / 142 · S 24 / 470 · UI 6 / 57 · E2E 2 / 6.

Static import check: every `from app|database|tools|tests ... import name` in `tests/test_*.py` resolves to an
existing module and top-level name (0 broken). No test references `stormy`.

---------------------------------------------------------------------------------------------------

## 3. Do the fakes hide integration problems?

* LLM providers: request building and response mapping are unit-tested against hand-written payloads
  (`test_extraction_providers.py:41-46, 86-91, 154-161`). No recorded real response, no SSE/streaming, no
  tool-use/`refusal`/multi-block Anthropic content, no real boto3 client (only an object with `converse`).
  `urllib_transport` (`app/extraction/providers.py:91-103`) and `BedrockProvider._runtime`
  (`providers.py:262-272`) are never executed by a test.
* All pipeline/UI/evaluation tests replace the provider through `provider_factory`
  (`extraction_db_helpers.py:187-207`) and recognise the request by regexes over the prompt text
  (`extraction_db_helpers.py:23-25`), so prompt-format drift breaks tests, but nothing checks that a real model can
  satisfy the prompt.
* Docling/PyMuPDF: genuinely exercised (`test_pdf_parser.py`, `test_end_to_end.py`, `test_equation_pdf.py:204-234`)
  on PDFs generated by `tests/factories.py`; all of it is skipped when the models cannot be loaded. The only real
  book is the opt-in `sample_book` test.
* Streamlit: real `AppTest` (`tests/ui_helpers.py:71-75`, `AppTest.from_function`) for all eight screens; `main.py`
  itself is not run (`ui_helpers.full_app` re-implements its wiring, 46-68). File upload widget, background runner
  polling and `st.rerun` loops are bypassed (FakeRunner / SyncRunner / `_handle_submit`).

---------------------------------------------------------------------------------------------------

## 4. Tautological / weak / order- or clock-dependent tests

* `test_evaluation_runner.py:39-60, 140-165`: the scripted model is generated from the reference (`names[0]`, first
  alternative of each fact), so "100% recall" is true by construction. It proves plumbing only (the docstring says so).
* `test_end_to_end.py:84-95`: wall-clock polling loop; the assertion at 98 (`statuses before the last are pending or
  processing`) can pass with a single observation.
* `test_extraction_providers.py:235-248`: relies on a process-wide cache of refused Bedrock fields; distinct model ids
  per test keep it order-independent today (INFERRED).
* `tests/extraction_helpers.py:63`: `ScriptedProvider` repeats its last scripted item for ever, so a test cannot
  detect one call too many unless it counts `provider.requests`.
* Cross-test-module imports (`tests.test_models.make_book`, `tests.test_pipeline.upload`,
  `tests.test_day5_integration.book`, `tests.test_structure_llm`, `tests.test_extraction_ui`,
  `tests.test_knowledge_ui`): helper code lives in test modules; `tools/evaluate_equations.py:27` and
  `tools/compare_math_engines.py:23` import `tests.factories` from production tooling.
* No-assert tests (`test_models.py::test_isbn_is_not_unique`, `test_storage_service.py::test_delete_missing_file_is_not_an_error`)
  are intentional "does not raise" checks.
* No duplicated or stale test modules were found (the stale `test_knowledge_extraction_service.py` mentioned in
  `docs/phase2/test-and-integrity-results.md:15` is gone).

---------------------------------------------------------------------------------------------------

## 5. Evaluation framework

### Dataset format (`app/evaluation/dataset.py`)
JSON, strict Pydantic (`extra="forbid"`). `EvaluationDataset{name, version, description, source{kind: inline|stored_book,
book_title}, review{prepared_by, prepared_on, status: draft|reviewed|approved}, categories, passages[]}`.
`ReferencePassage{key, pages, text | anchor (+document_sequence), exhaustive, expect_nothing, units[], relationships[]}`.
`ReferenceUnit{key, category, accept_categories, names[], required, facts[[alternatives]], forbidden[], quote, equation{tokens,
capture_status[], must_be_flagged, has_image, in_phase1, phase1{...}}}`. Digest = first 16 hex of sha256 of the dump (184-186).

### Committed datasets
| Dataset | Kind | Passages | Reference units | Required | Relationships (required) | Review |
|---|---|---|---|---|---|---|
| `latent_ebm_v1` v1.0.1 | stored_book (6 anchors, 339 chars of book text) | 6 | 46 (docs say 45) | 27 | 8 (4) | draft, "prepared_by: AI assistant (GitHub Copilot)" |
| `study_guide_v1` v1.0.0 | inline, invented text (6,082 chars) | 12 | 23 | 17 | 6 (1) | draft, same author |
No passage in either dataset is `exhaustive: true`; one passage per dataset is `expect_nothing`.

### Matching (`metrics.py:247-285`) — lexical only
* Candidate if observed category is in `{category} ∪ accept_categories` and
  (`name_score >= 0.5` and (no facts or fact coverage >= 0.34)) or (>= 2 facts and coverage >= 0.6).
* `name_score` (202-215): 1.0 if a reference name appears as a word sequence in the title and is at least half the
  title's words; else Jaccard over stemmed words (plural-s stripped).
* Score = name, or 0.5·name + 0.5·facts, + 0.25 if the unit's primary passage is the reference passage. Candidates are
  built across ALL passages (314), so a unit from another passage can satisfy a reference.
* Assignment (267-285): greedy one-to-one by descending score (not optimal assignment). One gold item cannot match
  many; leftovers that match an already-matched reference of the same passage are "redundant".
* Equations (598-647): per passage, greedy by share of reference `tokens` found as substrings of
  `math_form(original + latex + title + source_text + source_latex)`, threshold 0.6.
* No embeddings, no LLM judge, no human-label import.

### Metrics (key — exact definition — code)
| Key | Definition | Line |
|---|---|---|
| unit_recall | matched required non-equation refs / (matched required + unmatched required whose own category was executed on the passage) | 343-369, 396 |
| unit_recall.<cat> | same per reference category | 398-399 |
| multi_unit_recall | as recall, passages with >= 2 required covered refs | 370-374 |
| unit_precision | matched (required or optional) / (matched + redundant + unmatched units in exhaustive or expect_nothing passages) | 383-405 |
| empty_passage_accuracy | expect_nothing passages with no extra (non-equation) unit / such passages covered | 407-411 |
| possible_merges | count: missed required refs whose first name occurs in a matched unit's text of the same passage | 358-364 |
| key_fact_coverage | facts found (substring of normalised text, any alternative) / facts, over matched units only | 417-425, 218-221 |
| forbidden_phrase_units | count of matched units containing a forbidden phrase (substring) | 320, 426-428 |
| unsupported_flagged | units with open `unsupported_claim` / `source_quote_mismatch` flag | 429-431 |
| relationship_recall | required ref relationships with both ends matched AND relationship step run, that a stored edge connects (direction-sensitive unless related_to/contradicts) / those measurable | 521-581 |
| relationship_type_accuracy | of found, type in accepted list | 553, 582 |
| relationship_precision | stored edges between two matched units whose pair (either direction) is in the reference / stored edges between two matched units | 554-585 |
| primary_source_accuracy | matched units whose primary passage == reference passage / matched | 436-438 |
| page_accuracy | matched units with pages inside reference pages / matched units with pages | 439-441 |
| provenance_verified | units with `source_status == verified` / all observed units | 443-444 |
| target_source_rate | units whose primary passage == passage being extracted / ai-extracted units | 445-448 |
| quote_verification | verified quotes / quotes | 449-451 |
| schema_valid_calls | completed non-relationship attempts with outcome != schema_invalid / such attempts | 455-458 |
| first_attempt_success | executions with 1 attempt and not failed / executions | 459-461 |
| category_accuracy | matched units in the reference's primary category / matched | 462-463 |
| duplicate_rate | redundant non-equation units / all observed units (incl. equations) | 466-469 |
| duplicates_suppressed | sum of run.duplicate_count | 470-472 |
| equation_found | found / (covered or found) reference equations | 480-482 |
| equation_original_preserved / source_preserved / image_retained / page_retained / status_correct | over found equations (see 483-496, 623-640) | |
| equation_handled | found with accepted status and flagged when required / (covered or found) | 497-498 |
| executions, model_calls, retry_rate, failure_rate, needs_review_rate, processing_seconds, seconds_per_passage, run_seconds, input_tokens, output_tokens, estimated_cost | bookkeeping from executions/runs | 653-685 |

There is no F1, no unit-level semantic correctness, no evidence-entailment check, no inter-run agreement statistic,
no confidence interval.

### Attribution
`RunInfo` (127-139) records run id, status, model configuration id, provider, reported model, generation parameters
(temperature, max tokens, structured-output mode), run parameters and prompt name@version per run; dataset version +
digest are in every report. Good. BUT `evaluate_stored` aggregates every run of the book into one set of numbers
(`runner.py:309-314`), and the committed result merges four runs with two prompt versions (1.1.0 and 1.2.0), one with
`force=True` re-extraction, and one run with no provider/config id recorded
(`evaluation/results/latent_ebm_v1-stored-haiku.md:9-12`).

### Metric bugs / biases (reproduced with `f_metrics_toy.py`)
1. Fact matching is plain substring: `covered_facts("energy is low", [["y"]]) -> covered`;
   `"sum"` in "assumption"; `"8"` in "18 days" (`metrics.py:220`; the word-boundary test is OR-ed with a bare
   substring test, so it has no effect). Datasets contain such alternatives: `latent_ebm_v1` "y" (inference), "sum"
   (gibbs), "r1"/"r2"; `study_guide_v1` "8", "16", "40", "24", "31", "50", "gap".
2. A fact alternative or forbidden phrase that normalises to "" (symbols only) always matches (`metrics.py:220, 320`);
   an equation token that `math_form` reduces to "" always matches (`metrics.py:224-226`). Not triggered by the
   committed datasets (checked), latent defect.
3. Negation blind: "Entropy is not disorder and never increases" scores recall 1.0 and key-fact coverage 1.0 against
   facts [disorder],[increases].
4. Recall denominator asymmetry (`metrics.py:346-357`): a required reference whose own category was never extracted
   is counted when it happens to be matched through `accept_categories`, and dropped when it is not. Toy: two required
   `method` refs, only `concept` extracted, one matched -> recall 1/1 = 100%, the other "not_attempted". Visible in the
   committed result: "Recall: method 100.0% (1/1)" although method was never extracted
   (`latent_ebm_v1-stored-haiku.md:21`).
5. Same asymmetry for equations (`metrics.py:480`): `scored = covered or found`. Committed result: 5/5 "found" with 3
   of the 5 found only "while extracting a neighbouring passage" and the 6th (eq-ellipse) "not scored"
   (`...haiku.md:128-133`).
6. Precision ignores unmatched units unless the passage is `exhaustive`/`expect_nothing`; no committed passage is
   exhaustive, so in practice only redundant units and the one roadmap passage can lower precision. Toy: 1 matched + 2
   nonsense units -> precision 100%.
7. `key_fact_coverage` is conditioned on the match, and matching itself requires facts -> selection bias
   (acknowledged in `docs/phase2/evaluation-report.md:23`).
8. Relationship precision accepts either direction for every type (`metrics.py:559, 571`) while recall is
   direction-sensitive (528-529): a reversed `part_of` is a recall miss and a precision hit.
9. Equation units are excluded from extras/precision/empty-passage accuracy (`metrics.py:310, 379`) but included in the
   `duplicate_rate` denominator (467).
10. `observe()` silently drops units whose primary source is not a dataset passage (`runner.py:288`) and labels
    `passages_covered = all` when there are no executions (`metrics.py:503-505`).
11. `image_only` shortcut (`metrics.py:614-615`): any source-derived equation unit of the passage gets score 1.0.
No division-by-zero: `ratio()` returns None on a zero denominator (229-230); `token_coverage` cannot receive an empty
token list (schema `min_length=1`).

---------------------------------------------------------------------------------------------------

## 6. docs/phase2 — quantitative and completion claims

| # | Claim | Where | Assessment |
|---|---|---|---|
| D1 | "1435 passed, 7 skipped (unrelated), 0 failed"; "1442 collected"; "1 m 49 s" | completion-report.md:3, :75; test-and-integrity-results.md:3 | VERIFY against a real run. Static lower bound today 1376 cases in 67 files; three test files changed on 28 Nov after the report date (Bedrock work) |
| D2 | "+71 tests (1364 -> 1435)" | completion-report.md:35 | unverifiable from the repo |
| D3 | "About 730 of the tests cover Phase 2" | test-and-integrity-results.md:5 | VERIFY |
| D4 | per-file counts: knowledge_schemas 132, knowledge_models 59, prompts_parsing 50, pipeline 49, provenance 23, relationships 33, relationship_extraction 35, equation_capture 35, resumable 15, evaluation_metrics 32, evaluation_runner 17, migrations 6, day4_migration 3 | test-and-integrity-results.md:23-30, :69 | static: 88+, 53+, 32+, 49, 23, 33, 35, 35, 15, 31+, 17, 6, 3 (the `+` files parametrize over variables) |
| D5 | "The 7 skips are the sample_book structure tests" | test-and-integrity-results.md:3-4 | consistent with 7 functions in test_structure_sample_book.py; implies Docling + Tesseract were present |
| D6 | "No test calls a model or reads the application database" | test-and-integrity-results.md:8 | CONFIRMED by reading (guard conftest.py:79-89) |
| D7 | "36 foreign keys in the 11 Phase 2 tables" | test-and-integrity-results.md:59 | CONFIRMED (test_day5_integrity.py:14-58: 36 entries, 11 tables) |
| D8 | "Two manually reviewed reference datasets" | completion-report.md:32; also evaluation-report.md:3 "manually reviewed reference results", :21 "never produced by a model"; `app/evaluation/dataset.py:3-4` "written and reviewed by a person and is never produced by a model" | CONTRADICTED by the datasets themselves: `review.prepared_by = "AI assistant (GitHub Copilot)"`, `status = "draft"` (latent_ebm_v1.json:6-8) and by completion-report.md:15 |
| D9 | "Dataset latent_ebm_v1 v1.0.1, 6 passages, 45 reference units (27 required)" | evaluation-report.md:35 | file has 46 units (27 required) |
| D10 | "Required units found 88.2% (15/17): concepts 9/9, principles 5/7" | evaluation-report.md:39; completion-report.md:45-46 | 9+5 = 14 of 16; the missing 1/1 is "Recall: method" (never extracted, see metric bias 4) |
| D11 | "Precision 74.1% (20/27)" | evaluation-report.md:41 | matches result file; n = 27 units, 0 exhaustive passages |
| D12 | "Key facts present 100% (60/60)" | evaluation-report.md:44 | matches; substring metric, selection-biased |
| D13 | "every matched unit cites the right passage and pages (20/20), all sources and quotes verify" (35/35, 37/37) | completion-report.md:45; evaluation-report.md:48-50 | matches result; note 10/35 units cite a passage other than the one extracted (same report :51) |
| D14 | "Equations Found / original expression kept 100% (5/5)" | evaluation-report.md:56 | 6 reference equations; 5/5 by the asymmetric denominator; 3 found via neighbouring context |
| D15 | "71.4% (15/21)" schema-valid, "64.7% (11/17)" first attempt, "0.47 retries", "17.1% (6/35)" redundant, relationships 1/3 | evaluation-report.md:47-55, :61 | match the result file |
| D16 | "Claude Haiku 5.5 ... `stormy-claude-haiku-5.5` ... four extraction runs ... prompt versions 1.1.0 and 1.2.0" | evaluation-report.md:12 | result file agrees; no `stormy` provider or configuration exists in `app/` or `config/llm_models.json` any more -> not reproducible from this commit |
| D17 | "one model on five passages" | completion-report.md:10-11; evaluation-report.md:82 | honest caveat; n is 17 required units scored |
| D18 | "configurable providers (Ollama, OpenAI, Anthropic, Stormy, any OpenAI-compatible server)" | completion-report.md:23 | Stormy absent from code; Bedrock (present in code) not mentioned anywhere in docs/phase2 |
| D19 | model list with nine `stormy-*` configurations | model-comparison.md:10-15 | `config/llm_models.json` has 3 ids: ollama-llama3.1-8b, openai-gpt-4o-mini, anthropic-claude |
| D20 | commands using `--model stormy-claude-haiku-5.5 ...` | model-comparison.md:50-52 | would fail with "Unknown model" today (`tools/evaluate_extraction.py:103-105`) |
| D21 | "~65 ms per passage of pipeline overhead against ~39 s of model time; linear to 300 passages" | completion-report.md:38; performance.md:13-17 | two data points (60, 300); 39.3 s from result file (196.3 s / 5 passages); benchmark not re-run |
| D22 | table: 3.5 s / 58 ms / 2,581 queries (60 passages); 19.6 s / 66 ms / 12,819 queries (300) | performance.md:13-14 | single runs, no variance; unverifiable without Postgres |
| D23 | read-back timings 1-12 ms | performance.md:18 | single runs |
| D24 | "Copy of the 839-row database at 1eb6b9dd22a0 ... Phase 1 tables byte-for-byte identical ... removed 4 attempts, 2 executions and 1 relationship" | test-and-integrity-results.md:71 | developer-database specific; unverifiable |
| D25 | "Development database after upgrade: revision 6a1c3d9e7f20; 35 units and 16 flags unchanged" | test-and-integrity-results.md:72; completion-report.md:37 | unverifiable; check current alembic head still is 6a1c3d9e7f20 |
| D26 | "every recovery scenario that was required is tested" | completion-report.md:9 | recovery is simulated in-process (KeyboardInterrupt, scripted timeouts); no process-kill or concurrent-runner test |
| D27 | "migrations are safe on the development database" | completion-report.md:9-10 | rests on D24; downgrade is destructive by the report's own words (test-and-integrity-results.md:71) |
| D28 | "All required inspection points exist and are tested" | test-and-integrity-results.md:76 | UI tests exist (25 AppTest cases in 3 files); wording stronger than a click-through |
| D29 | "Phase 2 can be considered complete as an engineering deliverable" | completion-report.md:8 | judgement; three open conditions listed in the same file |
| D30 | "Harness validated ... proves the metrics measure what they claim" | evaluation-report.md:15 | overstated: scripted model answers from the reference; metric biases 1-6 above are untested |

---------------------------------------------------------------------------------------------------

## 7. Coverage gaps (behaviour with no test found)

1. Real provider wire formats: no recorded OpenAI/Anthropic/Bedrock/Ollama response fixtures; `urllib_transport`
   and the boto3 client construction never run.
2. Any live or contract test against Ollama (the default local model) — none, not even opt-in.
3. Two extraction workers / two processes on one book: only the single-process "already running" check
   (`test_knowledge_extraction_pipeline.py:552-560`); no thread or multi-session race.
4. Crash recovery of a *running* extraction after process death: interruption is `KeyboardInterrupt` inside the same
   process; the 15-minute `ACTIVE_RUN_TIMEOUT` takeover is touched by one monkeypatched line (559).
5. Re-extraction (`force=True`) over units a human approved/rejected or annotated: no test (grep for
   approved/rejected in pipeline, resume and integration tests: only read filters).
6. Large documents: nothing above a few pages / 8 passages in tests; benchmark stops at 300 passages and is not a test.
7. Hostile uploads: zip bomb / highly compressed EPUB-DOCX, deeply nested XML, PDF with thousands of pages — none.
   Only truncated/corrupt/encrypted/zero-byte cases exist.
8. XSS / Markdown injection of model- or book-supplied text rendered by Streamlit: no test (only EPUB script
   stripping at parse time, `test_epub_parser.py:87-89`).
9. Migration downgrade step by step for every revision, and upgrade from each historical revision with data: only
   base<->head, Phase 1 head, and the Day 4 boundary.
10. `tools/*.py` `main()` functions: evaluate_extraction live path with a real registry, extract_knowledge `main`,
    check_migrations_on_copy (copy/drop), benchmark `main`/`--drop`, evaluate_equations, compare_math_engines.
11. Truncated model output is covered at the service level only (`test_extraction_service.py:160-165`); no test of
    truncation at the pipeline level (attempt outcome, flags) or of a provider reporting `length` with valid JSON.
12. Rate-limit behaviour across a whole run / backoff in the background runner; provider returning HTTP 200 with an
    error body.
13. Evaluation: tests for the substring/empty-token matching, the denominator asymmetry, multi-run aggregation in
    `evaluate_stored`, and any agreement of the metrics with human judgement.
14. Review workflow beyond approve/reject + note (no history, no undo, no concurrency) — partly "deferred by design".
15. The real `main.py` entry point and `st.file_uploader` path.
16. Docling/OCR paths in CI-like conditions: all skipped offline, so a clean checkout without models reports green
    with Phase 1 parsing untested.

---------------------------------------------------------------------------------------------------

## 8. Secrets, personal data, copyrighted text

* tests/, evaluation/, docs/: no credentials, tokens, e-mail addresses, user names or absolute home paths found
  (regex scan). Dummy values only (`tests/extraction_helpers.py:84` "test-value", `tests/test_structure_llm.py:189`
  "sk-secret", placeholder DB URLs `u:p@h/d`).
* `docs/phase2/model-comparison.md:12-15` and `evaluation-report.md:12,16` name an internal gateway ("Stormy") and its
  env var `STORMY_API_TOKEN` (name only, no value). `evaluation/results/latent_ebm_v1-stored-haiku.json` contains four
  run UUIDs of the development database.
* Copyright: `evaluation/datasets/latent_ebm_v1.json:18,79,95,173,226,287` hold six opening phrases (339 characters in
  total) of a real publication plus paraphrased key facts and reference names; the passage text is deliberately not
  copied. `evaluation/results/*.md|json` hold model-generated unit titles for the same pages. Low exposure.
  `study_guide_v1` is invented text.
* Outside my three directories but relevant: 435 equation-crop PNGs rendered from real uploaded books are tracked in
  git under `storage/equations/<document-id>/...` (`git ls-files storage`).

---------------------------------------------------------------------------------------------------

## 9. Findings

Real defects first, enhancements after.

| ID | Pri | Category | Status | Location | What is wrong | Why it matters |
|---|---|---|---|---|---|---|
| F-01 | P1 | Docs vs data | CONFIRMED | docs/phase2/completion-report.md:32; evaluation-report.md:3,21; app/evaluation/dataset.py:3-4 vs evaluation/datasets/latent_ebm_v1.json:6-8, study_guide_v1.json (review block) | Datasets are called "manually reviewed" / "written and reviewed by a person, never produced by a model", but both are AI-prepared drafts | The ground truth of every quality number is unreviewed machine output; headline wording misleads a reader who does not reach the caveats |
| F-02 | P1 | Reproducibility | CONFIRMED | docs/phase2/model-comparison.md:10-15,50-52; evaluation-report.md:12; completion-report.md:23 vs config/llm_models.json (3 ids), no `stormy` in app/ | The only real evaluation was produced with a provider/configuration (`stormy-*`) that no longer exists in the code; documented commands name unknown models; Bedrock is undocumented | Committed results cannot be reproduced or extended from this commit |
| F-03 | P1 | Metric bug | CONFIRMED (toy run) | app/evaluation/metrics.py:218-221 | Fact matching degenerates to raw substring ("y", "sum", "8" match inside other words); negation is invisible | `key_fact_coverage` (reported 60/60) and the fact gate of unit matching over-count; reference files contain such short alternatives |
| F-04 | P1 | Metric bias | CONFIRMED (toy run + committed result) | app/evaluation/metrics.py:343-369; evaluation/results/latent_ebm_v1-stored-haiku.md:21 | Required references of a never-extracted category count toward recall only when matched | Recall is biased upward; reported 15/17 includes a "method 1/1" that was never requested |
| F-05 | P1 | Metric bias | CONFIRMED | app/evaluation/metrics.py:480-482,497; ...haiku.md:128-133; evaluation-report.md:56 | Uncovered equations enter the denominator only when found | "Equations found 100% (5/5)" for 6 reference equations |
| F-06 | P1 | Metric design | CONFIRMED (toy run) | app/evaluation/metrics.py:383-405; datasets (no `exhaustive: true`) | Unmatched/hallucinated units are not counted against precision outside exhaustive passages, and no passage is exhaustive | "Precision 74.1%" is an upper bound that hallucinations cannot lower |
| F-07 | P1 | Evaluation validity | CONFIRMED | app/evaluation/runner.py:309-314; ...haiku.md:9-12 | Stored evaluation pools every run of the book: 4 runs, 2 prompt versions, forced re-runs, one run without provider/config id | The headline numbers are not attributable to one model+prompt+parameter set |
| F-08 | P1 | Sample size | CONFIRMED | evaluation-report.md:33-63; completion-report.md:43-47 | All quality figures rest on n = 17 required units / 5 extracted passages / 3 relationships / 5 equations, one model, one book, two of seven categories | No statistical power; four categories (method, framework, evidence, example) have never been measured on a real model |
| F-09 | P2 | Test infra | CONFIRMED by reading (effect UNKNOWN) | tests/conftest.py:37-40; tests/test_migrations.py:27-35; tests/test_day4_migration.py:21-28 | With `TEST_DATABASE_URL` set the migration fixtures downgrade the shared test database to base | CI using an explicit URL would break or silently run later DB tests on a wrong schema |
| F-10 | P2 | Coverage | CONFIRMED | tests/test_extraction_providers.py:41-46,86-91,154-161; app/extraction/providers.py:91-103,262-272 | Provider adapters are tested only against hand-written minimal payloads; real transport and boto client never run | Wire-format changes, multi-block content, refusals, error bodies would not be caught |
| F-11 | P2 | Coverage | CONFIRMED | tests/conftest.py:142-160; tests/test_pdf_parser.py:52-433; tests/test_end_to_end.py:62-65 | All real-parser and Phase 1 acceptance tests are skipped (not failed) when Docling models are unavailable | A green run on a fresh/offline machine says nothing about PDF parsing |
| F-12 | P2 | Test validity | CONFIRMED | tests/test_evaluation_runner.py:39-60,140-165; docs/phase2/evaluation-report.md:15 | Harness "validation" uses a model scripted from the reference; doc says it "proves the metrics measure what they claim" | Circular; F-03..F-06 passed unnoticed |
| F-13 | P2 | Docs accuracy | CONFIRMED | docs/phase2/evaluation-report.md:35,39 | "45 reference units" (file has 46); "15/17: concepts 9/9, principles 5/7" (sums to 14/16) | Small, but shows figures were not re-derived |
| F-14 | P2 | Docs staleness | INFERRED | docs/phase2/completion-report.md:3,75; test-and-integrity-results.md:3,23-30 | Test totals dated 25 Nov; test files changed 28 Nov; static count gives >= 1376 | Must be re-measured before being quoted |
| F-15 | P2 | Coverage | CONFIRMED | tests/test_knowledge_extraction_pipeline.py:552-560; tests/test_resumable_processing.py (in-process only) | No concurrent-run, process-kill or forced re-extraction-over-reviewed-units test | These are the realistic data-loss/duplication paths |
| F-16 | P2 | Coverage | CONFIRMED | tests/test_file_validation.py:109-125; tests/test_upload_service.py:143-160 | No zip-bomb/oversized-archive/very-large-document tests; no XSS/markup-injection test of rendered model text | Security and robustness untested |
| F-17 | P2 | Metric inconsistency | CONFIRMED | app/evaluation/metrics.py:528-529 vs 559,571 | Relationship recall is direction-sensitive, precision is not | A reversed directed edge is simultaneously a miss and a hit |
| F-18 | P3 | Metric edge cases | CONFIRMED (toy run) | app/evaluation/metrics.py:220,224-226,320 | Empty-normalising fact/forbidden/token strings always match | Latent; not triggered by committed datasets |
| F-19 | P3 | Metric bookkeeping | CONFIRMED | app/evaluation/runner.py:288; metrics.py:310,379,467,503-505 | Units without a dataset primary passage are dropped; equation units excluded from extras but included in duplicate-rate denominator; `passages_covered` = all when there are no executions | Slightly distorted denominators |
| F-20 | P3 | Layering | CONFIRMED | tools/evaluate_equations.py:27; tools/compare_math_engines.py:23 | Tools import `tests.factories` | Tools break if tests are not shipped |
| F-21 | P3 | Test hygiene | CONFIRMED | tests/extraction_helpers.py:63; cross-imports listed in section 4; tests/ui_helpers.py:46-68 | Scripted provider repeats its last answer; helpers live in test modules; `main.py` wiring duplicated in a helper | Hidden over-calling; fragile import graph; entry point untested |
| F-22 | P3 | Test hygiene | CONFIRMED | pytest.ini; tests/conftest.py:49-66 | No `--strict-markers`, no timeouts, no coverage config; three test databases are never dropped | Minor operational debt |
| F-23 | P3 | Data hygiene | CONFIRMED | `git ls-files storage` (435 PNGs under storage/equations/) | Equation crops of real uploaded books are committed | Possible third-party content in history (outside tests/evaluation/docs) |
| F-24 | P3 | Performance claims | CONFIRMED | docs/phase2/performance.md:13-18 | "Scales linearly" from two single runs; no variance; benchmark is not asserted by any test | Weak evidence for a scaling claim |

Enhancements (not defects): Hungarian assignment instead of greedy; an F1 and bootstrap intervals; an LLM- or
human-judged semantic sample; per-run (not pooled) stored evaluation by default; `exhaustive: true` on reviewed
passages; recorded-response contract tests per provider; an opt-in live smoke test for Ollama; property tests for the
metric text helpers.
