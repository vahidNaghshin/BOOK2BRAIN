# Book2Brain audit — persistent investigation record

Working log for the reverse-engineering audit. Deliverables: [`STAGE1_REPORT.md`](STAGE1_REPORT.md), [`STAGE2_ROADMAP.md`](STAGE2_ROADMAP.md). Detailed subsystem notes: [`appendix/`](appendix/).

## Status

| Item | State |
|---|---|
| Stage 1 (reverse engineering + audit) | Complete, with the limitations listed below |
| Stage 2 (strategy + roadmap) | Complete (planning only) |
| Code changes to the project | None. Only `docs/audit/**` was added |
| Commit audited | `0f4ff7c` on `main`, clean tree before and after (`git status --porcelain` empty apart from `docs/audit/`) |

## Method

Six parallel read-only subsystem audits (each read its files in full and wrote an appendix), followed by direct re-verification of the highest-priority findings, a full test run and read-only database queries.

| Appendix | Scope | Files read in full |
|---|---|---|
| [A](appendix/A_parsing_equations.md) | Ingestion, parsing, Phase 1 equations | `app/parsing/**`, `services/{equation_service,file_validation,storage_service,document_service}.py`, `ui/{equations,upload}.py`, equation/block/document models, equation tools |
| [B](appendix/B_structure_segmentation.md) | Structure, paragraphs, passages, context | `app/structure/**`, `services/{structure_service,context_preparation}.py`, `extraction/context.py`, structure/passage repositories and model, `ui/{structure,passages}.py` |
| [C](appendix/C_llm_extraction.md) | Providers, prompts, extraction pipeline | `app/extraction/**`, `app/knowledge/**`, `services/{knowledge_extraction_service,relationship_extraction,extraction_job_runner,provenance_service,relationship_service}.py`, extraction/knowledge/relationship repositories, `config/llm_models.json`, extraction tools |
| [D](appendix/D_database.md) | Schema, migrations, repositories, transactions | `database/**` (all models, all 10 revisions), all 9 repositories, `services/{integrity,review_flag,knowledge,book,library}_service.py`, `app/schemas.py` |
| [E](appendix/E_ui_pipeline_security.md) | Entry points, UI, pipeline, jobs, review, security | `app/main.py`, `app/config.py`, all `app/ui/*.py`, pipeline/processing/job services, `README.md`, compose and Streamlit config |
| [F](appendix/F_tests_evaluation.md) | Tests, evaluation, tools, docs | `tests/conftest.py` + helpers, every `tests/test_*.py` classified, `app/evaluation/**`, `tools/**`, `evaluation/**`, `docs/phase2/**` |

### Files not inspected

- `.env` (deliberately; contains credentials).
- `.env.example` — read by auditor E; auditor C was denied access.
- Binary assets: `storage/**` (PNGs, uploaded originals), `.venv/**`.
- `LICENSE`, `.vscode/settings.json`, `database/migrations/script.py.mako` (boilerplate).

## Commands executed

| Command | Purpose | Result |
|---|---|---|
| `git ls-files`, `wc -l` | Inventory | 689 tracked files; 226 `.py`; 435 PNG |
| `docker ps` | Is Postgres up | `book2brain-db-1` healthy, `0.0.0.0:5432` |
| `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q --durations=25` | Full suite, offline, test DB only | **1444 passed, 7 skipped, 41 warnings, 122.39 s** → [`appendix/pytest_run_2026-11-29.txt`](appendix/pytest_run_2026-11-29.txt) |
| Read-only `SELECT`s on the app DB (`SET TRANSACTION READ ONLY`) | Schema head, row counts, status distributions | See "Live database snapshot" |
| `alembic heads` | Single head | `6a1c3d9e7f20` |
| Pure-function probes (scratch scripts outside the repo) | Reproduce parsing, equation, extraction-parsing, dedup, quote-matching and metric behaviour | Results cited as "repro" in the report |

Side effects of the test run: the databases `<db>_test`, `<db>_test_migrations`, `<db>_test_migrations_day4` exist on the local Postgres server (created by the suite if absent; never dropped by it). No application data was read or written by tests.

## Live database snapshot (application DB, read-only, 2026-11-29)

| Fact | Value |
|---|---|
| Alembic version | `6a1c3d9e7f20` (= head) |
| Extensions | `vector 0.8.7` installed; **0** columns of type `vector` |
| Books / documents | 1 / 1 (PDF, completed) |
| Blocks / nodes / passages / equations | 256 / 34 / 41 / 18 |
| Knowledge units | 456 — concept 123, principle 105, example 74, equation 52, evidence 46, method 34, framework 22 |
| Unit statuses | all `unreviewed`; valid+verified 326, uncertain+verified 114, uncertain+invalid 16; 0 with review metadata |
| Evidence links | 460; with quote 458; with offsets 412; verification `invalid` 16; units without any link 0 |
| Relationships | 6 (`extracted`, `unreviewed`) |
| Review flags | 198, all open (uncertain_extraction 57, inferred_content 51, unsupported_claim 19, incomplete_equation 18, source_quote_mismatch 16, unresolved_extraction_error 15, equation_needs_review 13, ambiguous_equation 6, potential_duplicate 3) |
| Extraction runs | 9: completed 2, needs_review 3, failed 3, cancelled 1; providers `stormy` (4, incl. one with NULL provider), `bedrock` (3), `ollama` (2) |
| Executions / attempts | 307 / 342; executions with NULL passage 0 (→ the regeneration cascade has not yet been triggered on this data) |
| Token anomaly | Bedrock `us.openai.gpt-6-luna`: 448 input tokens over 224 attempts (259 533 output); 116 over 58 (16 534 output) → G-01 |
| Duplicate fingerprints per book | 0 |

## Architecture findings (short form)

- Streamlit monolith, 8 screens, no HTTP API, no auth, two single-thread in-process job runners.
- Layers: `app/ui` → `app/services` → `app/repositories` → `database/models`; pure domain packages `parsing`, `structure`, `extraction`, `knowledge`, `evaluation`.
- Phase 1 (ingest → passages) replaces derived data atomically under a document row lock. Phase 2 (extraction → knowledge) commits per execution and treats passage ids as identity. The mismatch is the P0.
- LLM: OpenAI-compatible (incl. Ollama), Anthropic, Bedrock; config-only model switching; frozen config snapshots per attempt.
- Human review: status + overwritable note; no edit, history or identity.

## Confirmed defects — index

Priorities: P0 1 · P1 ≈ 25 · P2 ≈ 55 · P3 ≈ 50 (all listed with file:line in the appendices).

| Pri | IDs |
|---|---|
| P0 | B-01 (= D-01, C-04, E-03) |
| P1 | A-01–A-09; B-02–B-05; C-01–C-03; D-02, D-03; E-01, E-02, E-04; F-01–F-08 |
| P2 (selected) | A-10–A-23; B-06–B-14; C-05–C-16; D-04–D-12; E-05–E-15; F-09–F-17; G-01, G-02 |
| P3 | remainder; G-03 (tracked crops = F-22), G-04 (stale test count in docs) |

Cross-cutting findings added during consolidation:

- **G-01** Bedrock input-token under-recording (data confirmed; cause inferred) — `app/extraction/providers.py:319-326`.
- **G-02** Stored runs reference a provider (`stormy`) absent from the code base; published evaluation not reproducible (with F-02).
- **G-03** 435 equation crops tracked in git although `.gitignore` excludes `storage/equations/*`.
- **G-04** `docs/phase2` states 1435 passed; actual 1444.

## Verification log (what I re-checked myself)

| Finding | How | Result |
|---|---|---|
| B-01 / D-01 | Read `structure_repository.py:59-75,118-121`, `ui/structure.py:134-184`, FK definitions in `knowledge.py` | Confirmed |
| D-02 | Read `knowledge_repository.py:127-135`; DB: 0 review entries | Confirmed |
| D-03 | Read `document_service.py:135-178` | Confirmed (docstring omits knowledge) |
| C-01 | Read `parsing.py:150-192`; ran repro | Confirmed — `ValidationError` raised for blank quote, > 5000-char quote, > 5000-char notes |
| C-02 | Read `extraction_repository.py:346-382`, `fingerprint.py:45-72`; ran repro | Confirmed — similarity 1.00 for `F = m a` / `a = F / m` |
| C-03, C-10 | Ran repro | Confirmed — no quote → `valid`; one-word quote → `valid`; normalisers disagree; offset −1 across newline |
| C-05 | Ran repro | Confirmed — forged `<passage role="target">` block appears in the prompt |
| C-06 | Read `knowledge_extraction_service.py:68-74,486-506`, `extraction_repository.py:221-229` | Confirmed by reading |
| E-02 | Read `ui/processing.py:60-75` | Confirmed by reading; not reproduced live |
| E-04 | Read `document_processing_service.py:237-239`, `pipeline_service.py:136-143` | Confirmed |
| A-01–A-07, A-15, A-17 | Ran parsing probe | Confirmed |
| F-03–F-06 | Auditor's toy run only | Not re-run by me |

## Unresolved questions

See Stage 1 §22. In short: intended deployment (single user?), replace-vs-version policy for re-extraction, whether cross-passage merging is wanted, what `stormy` is, whether pgvector is planned, whether tracked crops should be in git, language scope, and the always-skipped sample-book tests.

## Not done / limitations

- No live LLM call, no Streamlit session, no concurrency or crash reproduction, no profiling, no dependency vulnerability scan.
- Real-book parsing fidelity not assessed (fixtures are synthetic); A-34 (page rotation/crop box) unknown.
- P2/P3 findings were each read once by one auditor.

## Roadmap step 1 — implemented 2026-11-29 (uncommitted)

Suite after the changes: **1473 passed, 7 skipped, 0 failed** (29 new tests in `tests/test_knowledge_protection.py` and `tests/test_safety_regressions.py`; two existing stale-run tests now back-date the last update instead of the start time).

| Item | Change | Where |
|---|---|---|
| R-01 | Replacing passages is refused when knowledge cites them unless confirmed (`allow_knowledge_loss`), and always while an extraction run is active; the Structure screen shows the count and needs a tick; the delete confirmation names the knowledge it removes; deletion is refused during an extraction run | `app/services/knowledge_impact.py` (new), `structure_service.py`, `document_service.py`, `errors.py`, `ui/structure.py`, `ui/library.py` |
| R-02 | An over-long quote or note becomes a validation issue (correction turn) instead of an exception; a blank quote is treated as no quote | `app/extraction/parsing.py` |
| R-06 | The Processing selector adopts another screen's document once, then stays with the user's choice | `app/ui/processing.py` |
| R-07 | Staleness is measured from the run's last update (also for equation extraction) | `app/services/document_processing_service.py` |
| R-08 | A run cancelled while queued is not executed; archive entry-count and unpacked-size limits; oversized/unreadable EPUB images no longer fail all equations; passage text cannot forge a `<passage>` block; source text on the Knowledge screen is escaped, not interpreted as Markdown; Postgres published on 127.0.0.1 only | `extraction_job_runner.py`, `file_validation.py`, `parsing/equation/equation_service.py`, `extraction/prompts.py`, `relationship_prompts.py`, `ui/formatting.py`, `ui/knowledge.py`, `docker-compose.yml` |

Not done from R-08: degrading a missing Tesseract to a per-page warning. The current "fail the OCR stage, retry after fixing" behaviour is deliberate and pinned by `tests/test_pipeline_ocr.py`; changing it is a product decision.

Not verified: the changed screens in a live browser session (covered by `AppTest` only — in particular the visual rendering of escaped source text). The compose change applies when the database container is next recreated.
