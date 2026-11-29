# Book2Brain — Stage 2: Improvement Strategy and Refactoring Roadmap

Date: 2026-11-29 · Based on [`STAGE1_REPORT.md`](STAGE1_REPORT.md) · **Planning only — nothing here has been implemented.**

Finding IDs refer to Stage 1 and the appendices. Each item states: problem, why it matters, evidence, recommendation, affected components, dependencies, risk, testing, and how existing behaviour is preserved.

## Ordering principle

1. Stop actions that destroy data (cheap guards first, root-cause fix second).
2. Fix confirmed correctness defects that are small and local.
3. Make stored statuses truthful, because everything downstream (review, metrics) reads them.
4. Add the review record, because it is the only legitimate source of quality data.
5. Only then measure quality, and only then optimise cost/performance.

```mermaid
flowchart LR
  R01["R-01 guards"] --> R10["R-10 stable passages"]
  R02["R-02..R-08 local fixes"] --> R09["R-09 truthful evidence"]
  R09 --> R11["R-11 review subsystem"]
  R10 --> R11
  R11 --> R12["R-12 evaluation repair"]
  R09 --> R12
  R13["R-13 job liveness"] --> R15["R-15 transactions"]
  R10 --> R18["R-18a/b overlap + group caps"]
  R11 --> R26["R-26 canonicalisation"]
  R11 --> R27["R-27 export"]
```

---

## Stage A — Critical fixes (do first)

### R-01 · Guard destructive regeneration and deletion — **P0**

| Field | |
|---|---|
| Problem | "Detect structure again" and "Regenerate passages" delete all passages; `knowledge_unit_passages` and `knowledge_relationship_passages` cascade away. No confirmation, and the caption does not mention knowledge. Document deletion removes all knowledge and reviews; its confirmation does not say so. |
| Evidence | `app/repositories/structure_repository.py:70-72,121`; `database/models/knowledge.py:416-418,542-544`; `app/ui/structure.py:138-144,168-183`; `app/services/document_service.py:135-178` (B-01, D-01, D-03, E-03) |
| Recommendation | In `StructureService.detect_structure` / `regenerate_passages`: count knowledge units and evidence links for the document; if any exist, raise a typed error unless an explicit `force=True` is passed. UI: show the counts and require a typed confirmation. Same pattern for `delete_document` (state "N knowledge units, M reviewed"). Refuse both while an extraction run is active. |
| Affected | `structure_service.py`, `document_service.py`, `ui/structure.py`, `ui/library.py`, `pipeline_service.py` (resume path must pass `force` only when no knowledge exists) |
| Dependencies | None. This is a stop-gap until R-10. |
| Risk | Low. Could block a legitimate pipeline resume if the guard is placed too low — put it at the service entry, not the repository. |
| Testing | New tests: regenerate with knowledge → refused; with `force` → proceeds and reports what was removed; delete shows counts. Existing structure tests must stay green (no knowledge present). |
| Preserves | Behaviour is unchanged for documents without knowledge. |
| Benefit | Removes the only one-click path to losing provenance. |

### R-02 · Catch validation errors when building items — **P1**

| Field | |
|---|---|
| Problem | `_build_item` constructs `SourceReference` / `Uncertainty` outside the `try`; a blank or > 5000-char quote or note raises, the passage fails as `unexpected_error`, and attempt rows, raw response and token usage are lost. |
| Evidence | `app/extraction/parsing.py:156-161,168-190` (C-01, reproduced) |
| Recommendation | Move `_build_item` inside the `try` and convert `ValidationError` into issues via `_from_pydantic`; treat a whitespace-only quote as "no quote". |
| Affected | `app/extraction/parsing.py` |
| Risk | Very low. |
| Testing | Parametrised test: blank quote, 5001-char quote, 5001-char notes → issues + correction turn, attempts recorded. |
| Benefit | No more silently lost paid calls. |

### R-03 · Make same-passage dedup type-aware and non-destructive — **P1**

| Field | |
|---|---|
| Problem | Near-duplicate test is Jaccard on body word sets and ignores titles: `F = m a` vs `a = F / m` = 1.00, so a distinct unit is dropped with only an info issue. |
| Evidence | `app/repositories/extraction_repository.py:374-378`; `app/knowledge/fingerprint.py:62-71` (C-02, reproduced) |
| Recommendation | (a) Equations: compare normalised expression strings (order-sensitive), not word sets. (b) Other types: require title-key equality *or* an order-sensitive similarity (token sequence ratio) above the threshold. (c) Never drop silently: store the unit and raise `potential_duplicate` (the flag code already exists) unless the fingerprint is identical. |
| Affected | `extraction_repository.py`, `fingerprint.py`, flag wiring in `knowledge_extraction_service.py` |
| Dependencies | None; complements R-26. |
| Risk | Low; slightly more units and flags. Existing data is unaffected. |
| Testing | Cases from the repro script as regression tests; existing duplicate tests updated deliberately. |
| Benefit | No knowledge lost to a heuristic. |

### R-04 · Restore EPUB text fidelity — **P1**

| Field | |
|---|---|
| Problem | `<sup>`/`<sub>` are flattened (`10⁶` → `106`), `<math>` tokens and the TeX annotation are both concatenated into prose, and block children of `li`/`td`/`dd` are glued without separators. |
| Evidence | `app/parsing/epub_parser.py:18,28-38,131-132,148-152,162` (A-01, A-02, A-15, reproduced) |
| Recommendation | Text collector: render `<sup>x</sup>` as `^{x}` (or Unicode where a single digit/sign), `<sub>` as `_{x}`; when a `<math>` element is met, emit one inline `$latex$` from the existing converter and skip its children; join block children with a space/newline. Also match namespace-prefixed MathML (A-05). |
| Affected | `epub_parser.py`, `equation_extractor.py:144` |
| Risk | Low. Text of already-processed EPUBs changes only if they are reprocessed (subject to R-01). |
| Testing | Fixture chapters with powers, chemical formulae, footnote markers, MathML with and without prefix, nested list/table content. |
| Benefit | The model stops receiving wrong numbers. |

### R-05 · Equation normaliser / validator defects — **P1**

| Field | |
|---|---|
| Problem | Trailing `,` marks a display equation INVALID (A-03); `y = f(2)` gets equation number 2 (A-04); `%` and `&` from MathML are unescaped and validate (A-06); text-layer agreement counts letters in command names and ignores Greek (A-07); `$5, i.e., 5$` is an equation (A-17); Phase 2 binding accepts a 1-character stored equation (A-09). |
| Evidence | `equation_validator.py:39-42,69-78,108-109,127-141`; `latex_normalizer.py:35,130-131`; `mathml_converter.py:100-107,208-213`; `equation_detector.py:18,52-54`; `app/services/equation_service.py:166-171` |
| Recommendation | Strip trailing sentence punctuation before the dangling-operator test; require the number pattern to be at the end *and* separated (`\quad`, `\tag`, or ≥ 2 spaces) and not a function argument; escape `%`, `&`, `#` in `mo`/`mtext`; compare symbol multisets after mapping Greek and removing command names; require math evidence (operator or letter adjacent to `$`) for `$…$`; minimum length / uniqueness for binding. |
| Affected | The five files above |
| Risk | Low; each is independent. Stored equations change status only on re-extraction. |
| Testing | One regression test per reproduced case (inputs are in `appendix/A_parsing_equations.md`). |
| Benefit | Fewer false INVALIDs, false numbers and wrong bindings. |

### R-06 · Processing screen selector — **P1**

| Field | |
|---|---|
| Problem | `processing_document` is overwritten with the remembered document before the selectbox is created; the user cannot switch documents. |
| Evidence | `app/ui/processing.py:64-73` (E-02; confirmed by reading, please reproduce in a live session first) |
| Recommendation | Use the shared `selection` helper the other screens use: initialise the widget key only when it is absent or no longer valid; write back to the shared key via `on_change`. |
| Risk | Very low. |
| Testing | `AppTest`: change the selectbox, assert the new document renders. |

### R-07 · Run staleness from last activity, not start — **P1**

| Field | |
|---|---|
| Problem | A processing run older than 120 minutes is considered stale even while alive; "Start" then fails the live run. Equation re-extraction is immediately stale. |
| Evidence | `document_processing_service.py:237-239,479,501-503`; `pipeline_service.py:138-143` (E-04, E-05) |
| Recommendation | Measure from `updated_at` (already touched on every stage commit) as an interim; replaced by the heartbeat in R-13. |
| Risk | Low. |
| Testing | Unit test with a run started 3 h ago and updated 1 min ago → not stale. |

### R-08 · Small safety fixes — **P1/P2**

- **Cancelled-while-queued still runs (C-06/E-08):** the worker must not start a run whose status is `cancelled` unless called through `resume`. `knowledge_extraction_service.py:72,493-500`.
- **Zip limits (A-10):** cap member count and total uncompressed size in `file_validation.py`; catch `DecompressionBombError`/`ValueError` per image (A-11).
- **Render source text verbatim (E-12):** use `st.text`/`st.code` for passages and quotes on the Knowledge screen.
- **Prompt tag forgery (C-05):** escape `<`/`>` in passage text or use a random per-request delimiter.
- **Missing Tesseract (A-13):** degrade to a per-page OCR warning instead of failing the PDF.
- **Postgres bind (E-14):** `127.0.0.1:${POSTGRES_PORT}:5432` in `docker-compose.yml`.

Each is a few lines with a matching regression test.

---

## Stage B — High-priority refactoring

### R-09 · Truthful evidence semantics — **P1**

| Field | |
|---|---|
| Problem | A unit with no quote is `valid` and `verified`; a one-word quote passes; four normalisers disagree, so a quote accepted at extraction can be flagged at verification; offsets are missing when the quote crosses a line break. |
| Evidence | `app/extraction/validation.py:37-40,181,192-202,288-296`; `app/services/provenance_service.py:39-40,106-109,217-221,270-271`; `relationship_parsing.py:23-24,124` (C-03, C-10, C-11; reproduced). Live DB: 412 of 460 links have offsets. |
| Recommendation | 1. One `quote_matching` module: normalise (Unicode quotes/dashes, whitespace, soft hyphens) while keeping a map back to original offsets; used by extraction, provenance, relationships and evaluation. 2. `verified` requires a located quote of a minimum length (e.g. ≥ 5 words or ≥ 30 characters, configurable); no quote → new status `unverified` with flag `no_source`. 3. A missing quote becomes a validation *error* for text categories so the correction turn asks for it (prompt 1.3.0). 4. Keep the name `valid` for structural validity only in the UI wording ("structure valid"), and never display it as a quality signal. 5. Relationships: same minimum for `extracted`. |
| Affected | `extraction/validation.py`, `provenance_service.py`, `relationship_parsing.py`, `prompt_texts.py` (new version), `ui/knowledge.py` labels, evaluation metrics |
| Dependencies | R-02. Do before R-11 and R-12. |
| Risk | Medium: status distributions shift (more `unverified`); one extra correction call for some passages. Existing rows are re-labelled only by an explicit "Verify sources" pass — provide a one-off, reversible re-verification command and report before/after counts. |
| Testing | Matrix test: no quote / short quote / curly-vs-straight / line-break / hyphenation, asserting identical verdicts at extraction and re-verification and correct offsets into the original text. |
| Preserves | Enum values stay; one value is added by migration to the CHECK list. |
| Benefit | "Verified" becomes a statement a reviewer can rely on. |

### R-10 · Stable passage identity (root cause of P0) — **P0**

| Field | |
|---|---|
| Problem | Passages get random UUIDs on every run and are replaced by DELETE + INSERT. Evidence links cascade; fingerprint, "already extracted" and dedup are keyed on passage id, so re-extraction duplicates the book. |
| Evidence | `segmentation.py:461`; `structure_repository.py:118-121`; `fingerprint.py:50-55`; `extraction_repository.py:248-261`; FK definitions in `knowledge.py` (B-01, B-11, C-04, D-01) |
| Recommendation | 1. Add `passages.stable_key` = hash(document id, node path titles, paragraph content hashes, segmentation config digest) — deterministic for identical input. 2. `replace_passages` becomes a diff: keep rows whose key is unchanged (same UUID), insert new, delete only those that disappeared. 3. Change `knowledge_unit_passages.passage_id` and `knowledge_relationship_passages.passage_id` to nullable `SET NULL` with a surrogate PK, so quote, offsets and verification outlive a passage; mark such links `source_status = stale`. 4. Fingerprint and skip logic use `stable_key` instead of the UUID. 5. Same treatment for `structural_nodes` only if needed (titles are already in the snapshot — probably not). |
| Affected | `segmentation.py`, `structure_repository.py`, `structure_service.py`, `database/models/structure.py`, `database/models/knowledge.py`, `fingerprint.py`, `extraction_repository.py`, `provenance_service.py`, one Alembic revision with back-fill |
| Dependencies | R-01 (guard stays as defence in depth). R-09 before or together (stale status). |
| Risk | Medium–High: schema change on the central evidence table; PK change on a link table; back-fill of 41 passages / 460 links in the current database. Mitigate with `tools/check_migrations_on_copy.py`, a reversible migration, and by landing steps 1–2 (additive) before 3–4. |
| Testing | New: identical re-run keeps every passage id and every link; changed segmentation config marks links stale but keeps quotes; re-extraction after regeneration creates no duplicates. Existing 36-FK delete-rule test (`test_day5_integrity.py`) updated deliberately. |
| Preserves | Extraction results and review decisions across re-processing. |
| Benefit | Removes the structural contradiction between Phase 1 and Phase 2. |

### R-11 · Review subsystem — **P1**

| Field | |
|---|---|
| Problem | Review is a status plus one overwritable JSON note. No edit, no history, no reviewer, no relationship review UI; approval is possible with invalid sources. |
| Evidence | `app/repositories/knowledge_repository.py:127-135`; `app/ui/knowledge.py:252-253,451-466`; `relationship_service.py:186-195` (D-02, D-08, E-10, E-11). Live DB: 0 of 456 units reviewed. |
| Recommendation | Tables: `review_events` (id, target unit/relationship, decision, reason code, comment, reviewer, created_at, unit_revision_id; append-only) and `knowledge_unit_revisions` (unit id, revision no, title/content/details, author = `model` or reviewer, created_at). Revision 1 is the original extraction and is immutable; an edit creates revision n+1 and an event `approved_with_changes`. `knowledge_units.review_status` stays as the denormalised latest decision; add `approved_with_changes` and `needs_investigation` to the CHECK list. Reviewer: a name set once per session in the sidebar (no auth required to start recording it). Policy: approving a unit whose `source_status` is `invalid`/`unverified` or that has open error-severity flags requires an explicit override recorded in the event. UI: side-by-side source (verbatim, quote span highlighted from offsets) and unit; edit form generated from the typed schema; history panel; relationship review. |
| Affected | New models + migration; `knowledge_service.py`, `knowledge_repository.py`, `relationship_service.py`, `ui/knowledge.py`; fingerprint recomputed on edit |
| Dependencies | R-09 (meaningful statuses), R-10 (so reviews survive reprocessing). |
| Risk | Medium. Additive schema; existing `metadata.review` entries (currently none) can be migrated into events. |
| Testing | Lifecycle tests for all five target states; original preserved after edit; history ordering; override recorded; concurrent review → second writer sees the first event (optimistic check on latest event id). |
| Preserves | Existing approve/reject buttons and statuses. |
| Benefit | Auditable human verification, and the data needed for honest quality metrics. |

### R-12 · Repair the evaluation harness — **P1 (before quoting any quality figure)**

| Field | |
|---|---|
| Problem | AI-drafted, unreviewed references presented as manually reviewed; n = 17; substring matching; recall, equation and precision metrics biased upward; results pooled across prompt versions. |
| Evidence | `app/evaluation/metrics.py:218-221,343-369,383-405,480-497,528-571`; `app/evaluation/runner.py:309-314`; `docs/phase2/evaluation-report.md` (F-01–F-08, F-12, F-13, F-17) |
| Recommendation | 1. Correct the docs now: label datasets as unreviewed drafts and withdraw the headline numbers. 2. Metrics: word-boundary matching; every required reference counts in recall whether or not its category ran (report per-category coverage separately); all reference equations in the denominator; precision over all evaluated passages with `exhaustive` passages reported separately; direction-consistent relationship precision/recall. 3. Attribution: evaluate one run (one model, one prompt version) at a time; refuse to pool. 4. Add adversarial tests (hallucinated units, negated facts, short tokens) so the harness is not validated only by a reference-following model. 5. Have a person review one dataset and mark passages `exhaustive`; report n and intervals. 6. Later: feed approved/rejected/edited decisions from R-11 into the report as the semantic-accuracy signal. |
| Affected | `app/evaluation/*`, `tools/evaluate_extraction.py`, `evaluation/datasets/*`, `docs/phase2/*` |
| Dependencies | R-09 for shared quote matching; R-11 for step 6. |
| Risk | Low technically; reported numbers will drop. |
| Testing | Toy cases from `appendix/F_tests_evaluation.md` as regression tests. |
| Benefit | Quality claims that can be defended. |

---

## Stage C — Medium-priority improvements

| ID | Pri | Problem (evidence) | Recommendation | Affected | Depends | Risk | Testing |
|---|---|---|---|---|---|---|---|
| R-13 | P2 | No heartbeat or restart recovery; liveness inferred from timestamps (E-06, E-07, C-07) | `heartbeat_at` on both run tables updated by the worker; on runner creation mark runs with an old heartbeat as `interrupted` (resumable); UI offers Resume directly | `job_runner.py`, `extraction_job_runner.py`, run models, one migration, `ui/processing.py`, `ui/extraction.py` | R-07 | Low | Simulated dead worker → run becomes resumable; live long run is not touched |
| R-14 | P2 | Cancel lost after last check; duplicate active runs; run and passage records committed separately (D-04, D-05, D-06) | Conditional update in `finish()` (`WHERE status = 'processing'`); partial unique index "one active run per book"; create run + records in one transaction | `extraction_repository.py`, migration | — | Low | Two-session tests |
| R-15 | P2 | Phase 2 repositories commit; helpers default `commit=True` (D-10) | Move commits to services (as Phase 1); helpers never commit | `extraction_repository.py`, `knowledge_repository.py`, `review_flag_service.py`, `relationship_service.py` and callers | R-14 | Medium (many call sites; strong tests) | Existing suite + rollback tests per operation |
| R-16 | P2 | Token and cost accounting: Bedrock input tokens ≈ 2 per call in stored runs; cost always NULL; counters by `+=` (G-01, C-18, D-11) | Inspect a real Converse `usage` payload (developer, with credentials) and sum cache-read/-write fields; allow prices in config; recompute run totals from attempts at finish | `providers.py:319-326`, `bedrock.py`, `extraction_repository.py` | — | Low | Recorded-payload test (see R-17) |
| R-17 | P2 | No real wire-format tests (F-10) | Commit sanitised recorded responses per provider (success, truncation, 429, 5xx, malformed) as fixtures; opt-in live smoke test for Ollama | `tests/` only | — | Very low | — |
| R-18a | P2 | Overlap text is part of the passage and is sent twice (B-04) | Store overlap separately (the columns exist) and pass it as context with `role="overlap"`; target text excludes it | `segmentation.py`, `context_preparation.py`, prompt | R-10 | Medium (changes passage text → keys) — do together with R-10 | Token-count and duplicate-rate comparison on a fixed fixture |
| R-18b | P2 | Unbounded equation groups (2× max) (B-05); ASCII-only sentence splitting (B-07) | Cap group size, split at the weakest glue; Unicode-aware sentence boundaries | `segmentation.py` | R-10 | Low | Repro cases from appendix B |
| R-19 | P2 | Structure mis-detections: TOC swallows first chapter; one-way back-matter (B-02, B-03) | Stop TOC region at a heading-like line; allow returning from back matter when a numbered chapter follows | `toc.py`, `hierarchy.py`, `numbering.py` | — | Low | Repro cases |
| R-20 | P2 | Truncated output handled by "return fewer items" (C-09) | On `length`, split the request (fewer categories or half the passage) or raise `max_output_tokens`; flag the passage if still truncated | `extraction/service.py`, `prompts.py` | — | Low | Scripted-provider test |
| R-21 | P2 | Bedrock discovery on every 2 s poll; failure uncaught (C-12) | Cache successes and failures; build the registry once per session; catch and show the error | `settings.py`, `bedrock.py`, `ui/extraction.py` | — | Low | — |
| R-22 | P2 | Prompt text not provable (C-14) | Store sha256 of the rendered system prompt on each attempt; test that released versions' hashes are pinned | `service.py`, attempt model, migration | — | Low | Golden-hash test |
| R-23 | P2 | Phase 2 has no integrity checks (D §6) | Extend `integrity_service`: every unit has a live or stale primary link; counters equal row counts; no cross-book links | `integrity_service.py` | R-10 | Low | Negative tests as in `test_integrity.py` |
| R-24 | P2 | Unpinned dependencies, no lock (E-15) | Pin versions; add a lock file | `requirements.txt` | — | Low | Fresh-venv CI job |
| R-25 | P2 | Misleading overview numbers (E-13); stale docs (E-19, C-27, G-04) | Scope counts to the selected document; show true totals; update README and phase-2 docs | `knowledge_service.py`, docs | — | Very low | — |

---

## Stage D — Long-term enhancements

| ID | Pri | Item | Notes |
|---|---|---|---|
| R-26 | P3 | Cross-passage canonicalisation (C-15) | Group units that state the same knowledge in different passages under one canonical unit with several evidence links. Needs a product decision (Stage 1 §22 Q3) and reviewer confirmation via R-11; embeddings may be justified here — the first real use for pgvector |
| R-27 | P3 | Export | JSON/Markdown export of approved units with evidence; trivial once R-11 exists |
| R-28 | P3 | Printed page labels and deep links (A-18) | Capture PDF page labels and EPUB page-list; link units to the Passages screen and show the page/crop |
| R-29 | P3 | Richer content schemas (schema_version 2) | Condition / exception / scope slots for concept, evidence and equation; variables with units for equations |
| R-30 | P3 | Optional model-judged support check | A second pass asking whether the quote supports the content; stored as a separate, clearly labelled signal — never merged into `verified` |
| R-31 | P3 | Cost/performance | Combine categories per passage or cache the shared prefix; bounded parallelism. Measure first on a full book |
| R-32 | P3 | Multi-user hardening | Authentication, per-user reviewer identity, localhost-only defaults. Only if deployment changes (Stage 1 §22 Q1) |
| R-33 | P3 | Hygiene | Remove `ingestion/`, `models/`, unused helpers; untrack `storage/equations`; rename the Phase 2 `EquationService`; drop pgvector if not planned |

---

## Suggested sequencing

| Step | Items | Outcome |
|---|---|---|
| 1 | R-01, R-02, R-06, R-07, R-08 | No one-click data loss; no lost attempts; UI usable |
| 2 | R-03, R-04, R-05, R-19 | Confirmed extraction/parsing defects closed, each with a regression test |
| 3 | R-09, R-17, R-16 | Statuses and usage numbers mean what they say |
| 4 | R-10 (+ R-18a, R-18b), R-23 | Evidence survives reprocessing; integrity checked |
| 5 | R-11 | Auditable review with edit and history |
| 6 | R-12 | Defensible quality measurement |
| 7 | R-13, R-14, R-15, R-20–R-22, R-24, R-25 | Reliability and maintainability |
| 8 | Stage D as product decisions are made | — |

Steps 1 and 2 are independent of each other and of everything else, touch no schema, and can be done in any order. Steps 4 and 5 each need one reversible migration; run `python -m tools.check_migrations_on_copy` before applying either to the working database.

## Authorisation

None of the above has been started. Implementation, migrations and any change to application behaviour require an explicit go-ahead.
