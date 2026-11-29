# Audit C — LLM integration and knowledge-extraction pipeline

Read-only audit. All paths relative to the repo root unless absolute. Status words: CONFIRMED = read in code
(and, where stated, reproduced with a pure-function snippet); INFERRED = follows from code read but depends on
something not read/executed; UNKNOWN = could not be established.

Repro script (no DB / network / LLM, run with `-B` so no bytecode was written into the repo):
`/private/tmp/claude-502/-Users-vnagh-Library-CloudStorage-OneDrive-DolbyLaboratories-Inc-Documents-Projects-Book2Brain/abfee916-4c93-4f6f-9ba7-bb6fae8aa81c/scratchpad/audit/c_repro.py`
`git status --porcelain` was empty after the audit.

Not read: `.env` (forbidden) and `.env.example` (permission denied by the harness) — env documentation taken
from `app/config.py` and README lines 361-379 only.

---------------------------------------------------------------------------------------------------

## 1. Per-file inventory

| File | Responsibility | Key classes / functions | Callers | Status |
|---|---|---|---|---|
| app/extraction/providers.py (356) | Provider adapters behind `LlmProvider.complete(LlmRequest)->LlmResponse`; HTTP transport (urllib); HTTP status -> error taxonomy | `LlmMessage`, `LlmRequest`, `LlmResponse`, `LlmProvider` (Protocol, :75), `urllib_transport` :91, `raise_for_status` :120, `OpenAIChatProvider` :163, `AnthropicProvider` :209, `BedrockProvider` :250, `PROVIDER_FACTORIES` :337, `create_provider` :345 | extraction/service.py, extraction/check.py | Live, clean |
| app/extraction/bedrock.py (229) | boto3 session (AWS_PROFILE, optional SSO_ROLE check via STS), AWS error mapping, per-model "rejected field" memory, model discovery | `create_session` :45, `map_aws_error` :68, `rejected_field` :115, `list_bedrock_models` :164, `discover_bedrock_models` :201, global `last_discovery_problem` :38 | providers.py, settings.py, check.py, tools/extract_knowledge.py, ui/extraction.py | Live |
| app/extraction/bedrock_ranking.py (75) | Hand-kept regex -> approx output price table, used ONLY to sort the Bedrock model menu | `approximate_output_price` :70 | bedrock.py:198 only | Live (cosmetic); not used for cost |
| app/extraction/check.py (118) | CLI `python -m app.extraction.check` (list / ping / sample extraction); `test_connection` reused by the service | `test_connection` :37, `run_extraction` :63, `main` :78 | services/knowledge_extraction_service.py:33,253 | Live |
| app/extraction/context.py (85) | Context-window fit: chars/token estimate, drop furthest neighbours, never truncate target | `fit_context` :41, `describe` :69, `input_budget` :25 | extraction/service.py:133, services/context_preparation.py:74 (run twice per call) | Live, duplicated invocation |
| app/extraction/errors.py (56) | Error taxonomy | `ExtractionError`, `ModelConfigError`, `ProviderError` (+`code`, `retryable`, `retry_after`), Timeout/RateLimit/Connection/Response (retryable), Auth/Request (not) | everywhere | Live, clean |
| app/extraction/model_config.py (235) | Frozen Pydantic model config + registry (file + extra configs, default id, per-category overrides) | `LlmModelConfig` :54, `ProviderKind` :33, `StructuredOutputMode` :41, `ModelRegistry` :164 (`from_file`, `select`, `for_category`) | all of extraction, services | Live, clean |
| app/extraction/parsing.py (200) | Locate JSON, structural validation, build `ExtractedKnowledge` | `extract_json_text` :63, `parse_response` :107, `_build_item` :167, `_RawItem` :39 | extraction/service.py:151, relationship_parsing.py:16 | Live; defect C-01 |
| app/extraction/prompt_texts.py (234) | Prompt wording (rules, envelope, 7 category specs, correction intro) | `GENERAL_RULES`, `CONTEXT_RULES`, `USER_INTRO_1_0/1_1`, `SOURCE_LINE`, `ENVELOPE`, `CATEGORIES`, `CORRECTION_INTRO` | prompts.py | Live |
| app/extraction/prompts.py (194) | Versioned templates, rendering, JSON schema for structured output, correction message | `PromptTemplate` :23, `_passage_tag` :103, `render_correction` :131, `PROMPTS` :178, `get_prompt` :185 | service.py, context.py, context_preparation.py, knowledge_extraction_service.py:365 | Live; C-05 |
| app/extraction/relationship_prompts.py (141) | Relationship prompt (single version 1.0.0), request types | `UnitSummary`, `RelationshipRequest`, `SYSTEM` :48, `RelationshipPrompt` :84 | services/relationship_extraction.py, relationship_parsing.py | Live |
| app/extraction/relationship_parsing.py (139) | Parse/validate relationship answer; endpoint resolution; quote check | `parse_relationships` :57, `ProposedRelationship` :28 | services/relationship_extraction.py:117 | Live |
| app/extraction/results.py (298) | DTOs: request, issues, quality, extracted item, attempt record, execution metadata, result | `PassageInput`, `ExtractionRequest`, `ValidationIssue`, `ValidationStage`, `Severity`, `QualityAssessment`, `ExtractedKnowledge`, `AttemptRecord`, `ExecutionMetadata`, `ExtractionResult` | everywhere | Live; `ExecutionMetadata.run_fields` :249 unused in app code |
| app/extraction/service.py (454) | Stateless "one passage+category in, validated result + full attempt metadata out"; generic retry/correction loop | `ExtractionService.extract` :117, `call_with_retries` :188, `_attempt` :276, `_metadata` :324, `_succeeded` :360, `_failed` :430 | services/knowledge_extraction_service.py, services/relationship_extraction.py, check.py | Live, clean |
| app/extraction/settings.py (74) | `ExtractionSettings`, registry loading (file + Bedrock discovery), `.env` merge | `ExtractionSettings` :17, `load_model_registry` :58, `load_environment` :69 | services, tools | Live; C-12 |
| app/extraction/validation.py (353) | Source validation (ids, pages), semantic heuristic (quote / expression substring), quality indicators, attempt outcome classification | `normalise` :37, `validate_sources` :54, `SourceTextSupportValidator` :171, `assess_quality` :261, `settle_status` :288, `classify_outcomes` :321 | extraction/service.py | Live |
| config/llm_models.json (45) | Model definitions | 3 entries | settings.py | Live |
| app/config.py (134) | pydantic-settings `Settings` incl. `extraction_*` | `Settings`, `get_settings` | everywhere | Live |
| app/knowledge/content.py (343) | 7 typed content models (`extra="forbid"`) + `title/body/summary` projections | `ConceptContent` ... `EquationContent`, `CONTENT_MODELS` :335 | parsing, schemas, prompts | Live, clean |
| app/knowledge/fingerprint.py (71) | sha256 fingerprint + Jaccard word similarity | `content_fingerprint` :50, `similarity` :66, thresholds :19,:21 | extraction_repository.py | Live; C-02 |
| app/knowledge/records.py (189) | Schema <-> ORM conversion | `unit_to_record`, `unit_from_record`, `relationship_to_record`, `run_to_record` | repositories, services | Live |
| app/knowledge/relationships.py (81) | Allowed (type, source category, target category) matrix | `RELATIONSHIP_RULES` :24, `check_relationship_types` :72 | relationship_parsing, relationship_service, relationship_prompts | Live |
| app/knowledge/schemas.py (238) | Envelope schemas: `SourceReference`, `Uncertainty`, `KnowledgeUnitCreate/Read`, relationship + run schemas | as named | everywhere | Live |
| app/knowledge/types.py (215) | Enums | see section 3 | everywhere | Live |
| app/services/knowledge_extraction_service.py (942) | Orchestration: scope, plan, create/execute/resume/cancel run, per-pair extraction, persistence hook (provenance, equations, flags), relationships, status | `KnowledgeExtractionService` :196, `execute_run` :486, `_extract_pair` :596, `_after_store` :668, `_finalize_unit` :683, `create_extraction_service` :909 | ui/extraction.py, extraction_job_runner.py, tools/extract_knowledge.py, tools/benchmark_extraction.py | Live; long but coherent |
| app/services/relationship_extraction.py (216) | Separate LLM pass per passage for relationships + storage | `RelationshipExtractionService.candidates` :60, `extract_for_passage` :106 | knowledge_extraction_service.py:523,786 | Live |
| app/services/extraction_job_runner.py (79) | In-process `ThreadPoolExecutor(max_workers=1)` background runner | `ExtractionJobRunner.start` :39, `resume` :59, `_execute` :71 | ui/extraction.py:42-44 (`st.cache_resource`) | Live; C-06, C-07 |
| app/services/provenance_service.py (309) | Capture source links + snapshot, verify references, raise/resolve source flags | `capture` :90, `verify_unit` :169, `_check_link` :257 | knowledge_extraction_service.py:694,709; tools | Live; C-10 |
| app/services/relationship_service.py (195) | Validate + store relationship, merge equivalent edge, flag suggestions | `RelationshipService.create` :69, `_require_evidence` :113, `_merge` :124 | relationship_extraction.py:171, UI | Live |
| app/services/context_preparation.py (83) (not in the brief, read because it builds the request) | Builds `ExtractionRequest` with neighbours + chapter/section | `ContextPreparer.prepare` :58 | knowledge_extraction_service.py:519,597,828 | Live |
| app/repositories/extraction_repository.py (657) | Runs, passage records, executions/attempts, unit storage, duplicate detection | `store_execution` :277, `find_duplicate` :348, `finish_passage` :549, `build_execution` :90 | services | Live; C-02 |
| app/repositories/knowledge_repository.py (135) | Browse/filter units, attempt outcome counts, `set_review` | `KnowledgeRepository` | knowledge_service (other auditor) | Live |
| app/repositories/relationship_repository.py (63) | Edge lookup/listing | `find_edge` :20 | relationship_service | Live |
| database/models/knowledge.py (730) | Tables: extraction_runs, extraction_executions, extraction_attempts, knowledge_units, knowledge_unit_passages, knowledge_relationships(+_passages), extraction_passage_records, review_flags, equation_sources, equation_reconstructions (unused: "Nothing writes here yet" :699) | as named | all | Live |
| tools/extract_knowledge.py (251) | CLI: list, outline, plan, run (synchronous), dry-run, resume, status, verify-sources | `main` :120, `_run` :168 | operator | Live |
| tools/benchmark_extraction.py (245) | Pipeline overhead benchmark with a scripted provider on a `<db>_benchmark` database (creates DB, runs alembic) | `Scripted` :103, `main` :169 | operator | Live; touches a DB server (creates a database) |

---------------------------------------------------------------------------------------------------

## 2. Reconstructed call flow (file:line at each hop)

Entry points
- UI: `app/ui/extraction.py:240-252` `_start` -> `get_job_runner().start(...)` (`@st.cache_resource` singleton, :42-44).
- Runner: `app/services/extraction_job_runner.py:51-57` — `create_run` in the caller thread (own session), then
  `executor.submit(self._execute, run_id)`; `_execute` :71-76 opens a new `session_scope()` and calls `execute_run`.
- CLI: `tools/extract_knowledge.py:241-245` — `create_run` then `execute_run` synchronously in the same session;
  `--dry-run` :232-238 -> `dry_run` (calls the model, stores nothing); `--resume` :180-183.
- Debug CLI: `app/extraction/check.py:78`.

Steps
1. Service wiring `knowledge_extraction_service.py:909-920`: `load_environment()` (`settings.py:69-72`, `.env` values with
   `os.environ` winning) and `load_model_registry` (`settings.py:58-66`: JSON file + `discover_bedrock_models`).
2. `create_run` :336-392: categories -> `_registry_for(model_id)` :255-263 (explicit model => registry with that default and NO
   per-category overrides) -> `_configs` :275 (`check_ready`: active + key/AWS_PROFILE present, `model_config.py:153-161`) ->
   `plan` :302-334 (passage selection `PassageRepository.select(scope, limit, offset)` :318; skip set
   `finished_pairs` `extraction_repository.py:248-261` = any usable execution of (passage, category) in ANY run) ->
   guards :355-362 (no passages / nothing to do / `has_active_run` within `ACTIVE_RUN_TIMEOUT` 15 min :71) ->
   run row with `model_snapshot` (only when a single config) + parameters :367-390 -> one pending
   `ExtractionPassageRecord` per passage :391 (`extraction_repository.py:493-501`).
3. `execute_run` :486-573: status gate :493-500; rebuild scope/extractor/configs from `run.parameters` :501-511;
   `done = run_pairs(run)` plus `finished_pairs` unless force/redo :514-518; `ContextPreparer` :519; `mark_started` :528.
4. Loop passages :531; per passage `refresh_status` cancel check :532, `start_passage` :535; per category skip/cancel
   check :538-542, `_extract_pair` :544; consecutive-failure stop :545,556-561; relationships :547-552;
   `finish_passage` :553 (`extraction_repository.py:549-586`, status derived from the latest execution per kind).
5. `_extract_pair` :596-643: `preparer.prepare` (`context_preparation.py:58-82`): neighbours N each side
   (`extraction_context_passages`, default 1), `PassageInput` with chapter/section titles, `fit_context`.
6. `ExtractionService.extract` (`extraction/service.py:117-186`): `check_ready` :122, `get_prompt` :128 (pinned or latest),
   `fit_context` again :133 (`context.py:41-66`: chars/4 estimate, budget = (window - max_output) * (1 - 0.1); drops the
   furthest neighbours alternately; target never truncated; not fitting => `context_window_exceeded` :138-145).
7. Request: `call_with_retries` :188-255; `LlmRequest(system, messages, json_schema)` :221; system =
   `PromptTemplate.render_system` (`prompts.py:40-50`), user = `render_user` :52-61 (`<passage id role pages chapter section>`
   tags, `_passage_tag` :103-114), schema = `output_schema` :63-100.
8. Provider adapter (`providers.py`): OpenAI-compatible :166-206 (`max_completion_tokens` for openai, `max_tokens` otherwise
   :172; `response_format` json_schema / json_object :178-184); Anthropic :214-247 (prompt-only JSON); Bedrock Converse
   :274-329 (drops rejected optional fields and remembers them per model, :297-311).
9. Validation closure `service.py:150-169`: `parse_response` (`parsing.py:107-164`) -> if no errors `validate_sources`
   (`validation.py:54-98`) -> `finish_reason == "length"` adds `truncated_response` error :157-165 -> if still no errors
   `run_semantic_validation` (`validation.py:222-233`, `SourceTextSupportValidator` :171-216).
10. JSON location `parsing.py:63-72`: strip; if the whole text is one fenced block take its body; if it does not start with
    `{`, slice first `{` .. last `}`; `json.loads`. No repair.
11. Structural validation: `_RawItem` (`extra="ignore"`) :39-49, category check :144-155, content model (`extra="forbid"`,
    `content.py:32`) :156-160; any error => `result.items = []` (all-or-nothing) :162-163.
12. Retry policy `service.py:214-250`: provider error -> retry only if `retryable` (timeout, rate limit, 5xx/unreachable,
    malformed provider body) with backoff `retry_backoff * 2^(n-1)` or `Retry-After`, capped at `max_backoff` (:268-270);
    validation error -> correction turn `[user, assistant(previous answer truncated to 20k chars), user(render_correction)]`
    :244-248. One shared budget: `max_retries` (default 2 => 3 calls; per-model override :207).
13. Success `_succeeded` :360-405: `assess_quality` (`validation.py:261-285`), within-response duplicate warning (same type +
    normalised title, :249-258), `settle_status` :288-296 (VALID unless uncertain / non-explicit basis / any warning /
    incomplete equation), review reasons :407-419, status SUCCEEDED or NEEDS_REVIEW :394.
14. Back in `_extract_pair`: `_to_units` :645-657 (`ExtractedKnowledge.to_unit_create`, `results.py:153-176`); on Pydantic error
    the whole execution becomes `unit_conversion_failed`.
15. Persistence `store_execution` (`extraction_repository.py:277-344`) — ONE transaction: execution + attempts flushed :293-295;
    per unit `find_duplicate` :298 (:348-381) -> skip + `duplicate_skipped` info issue, else `unit_to_record`, fingerprint :311,
    `same_title_elsewhere` metadata :312-314, `find_possible_duplicate` :315; `after_store` hook :325-326; run counters
    :328-342; single `commit` :343. On any exception: rollback and store a `storage_failed` execution with no units
    (`knowledge_extraction_service.py:609-620`).
16. Hook `_after_store` :668-681 -> `_finalize_unit` :683-734: `ProvenanceService.capture` (`provenance_service.py:90-122`:
    link pages/node, exact `str.find` quote offsets, 600-char excerpt snapshot), equation capture, `verify_unit` :709
    (`provenance_service.py:169-242`), flags: SOURCE_OUTSIDE_TARGET, UNCERTAIN_EXTRACTION, INFERRED_CONTENT, LOW_CONFIDENCE
    (< 0.5), UNSUPPORTED_CLAIM, CONTEXT_REDUCED; `_flag_attempts` :736-752 (UNRESOLVED_EXTRACTION_ERROR,
    REPEATED_VALIDATION_FAILURE at >= 2).
17. Equations only: `_keep_unread_equations` :754-779 stores source-derived units for Phase 1 equations no unit covers
    (separate transaction, `store_source_units` `extraction_repository.py:624-649`).
18. Relationships (optional, separate LLM pass per passage) `_extract_relationships` :783-808 ->
    `RelationshipExtractionService.extract_for_passage` (`relationship_extraction.py:106-151`): candidates = units whose
    PRIMARY source is this passage + up to N (default 10) earlier units of the same chapter :60-84; needs >= 2; same
    `call_with_retries`; `parse_relationships` (`relationship_parsing.py:57-139`); store via `RelationshipService.create`
    (`relationship_service.py:69-98`); execution of kind "relationship" (`store_relationship_execution`
    `extraction_repository.py:602-620`).
19. Run end `_finish` :579-592: failed (all failed) / needs_review / completed from passage record counts.
    Exceptions: KeyboardInterrupt -> cancelled :562-565; any other -> rollback, run failed `run_error`, re-raise :566-570.
20. Status transitions. Run: pending -> processing -> completed | needs_review | failed | cancelled (resume from failed,
    cancelled, stale processing, or finished-with-failures :409-452). Passage record: pending -> processing -> completed |
    needs_review | failed. Execution: succeeded | needs_review | failed. Attempt: outcome valid | invalid | provider_error,
    status completed | provider_error, plus `validation_outcome(s)`. Unit: validation_status valid | uncertain (pending /
    invalid are never set by this pipeline), source_status verified | invalid, review_status unreviewed.

---------------------------------------------------------------------------------------------------

## 3. Enumerations (exact values, app/knowledge/types.py)

- KnowledgeType :6-14: `concept`, `principle`, `method`, `framework`, `evidence`, `example`, `equation`
- RelationshipType :17-31: `supports`, `illustrates`, `implements`, `describes`, `part_of`, `depends_on`, `contradicts`,
  `related_to`, `derived_from`, `example_of`, `applies_to`
- RelationshipOrigin :100-106: `extracted`, `ai_suggested`, `manual`
- KnowledgeOrigin :109-117: `ai_extracted`, `ai_interpretation`, `ai_reconstructed`, `source_derived`, `human`
- ValidationStatus: `pending`, `valid`, `uncertain`, `invalid`; ReviewStatus: `unreviewed`, `approved`, `rejected`, `needs_changes`
- ExtractionRunStatus: `pending`, `processing`, `completed`, `needs_review`, `failed`, `cancelled`
- PassageStatus: `pending`, `processing`, `completed`, `failed`, `needs_review`
- ValidationOutcome :204-215: `schema_valid`, `schema_invalid`, `source_invalid`, `semantic_concerns`, `unsupported_content`,
  `duplicate`, `needs_review`, `not_validated`
- ExpressionStatus: `complete`, `partial`, `ambiguous`, `failed`; ReconstructionStatus: `not_attempted`, `not_needed`,
  `reconstructed`, `partial`, `failed`
- ReviewFlagCode :156-176 (17 codes) incl. `unsupported_claim`, `potential_duplicate`, `repeated_validation_failure`,
  `unresolved_extraction_error`, `ai_suggested_relationship`, `context_reduced`, `source_outside_target`
- Validation stages (`results.py:95-99`): `structural`, `source`, `semantic`, `quality`; severities `error`, `warning`, `info`
- Relationship type rules: `app/knowledge/relationships.py:24-64` (e.g. `supports`: evidence -> concept/principle/method/framework;
  `related_to`: any -> any).
- README.md:460 lists a relationship type `explains` and an origin `system`; neither exists in types.py (doc drift).

## 4. Configured models

config/llm_models.json
| id | provider | model | deployment | window | max out | structured | timeout | active | cost fields |
|---|---|---|---|---|---|---|---|---|---|
| ollama-llama3.1-8b | ollama | llama3.1:8b | local (http://localhost:11434/v1) | 8192 | 2048 | json_mode | 180 s | yes | none |
| openai-gpt-4o-mini | openai | gpt-4o-mini | hosted (OPENAI_API_KEY) | 128000 | 4096 | json_schema | 90 s | yes | null / null |
| anthropic-claude | anthropic | `set-the-model-name-you-use` (placeholder) | hosted (ANTHROPIC_API_KEY) | 200000 | 4096 | none | 60 s default | NO | none |

Plus every text chat model discovered from AWS Bedrock at registry load (`bedrock.py:164-198`): id `bedrock-<call id>`,
timeout 180 s, temperature 0.0 default, `context_window=None`, `max_output_tokens=4096`, no prices.
Selection: `EXTRACTION_MODEL_ID` (default), `EXTRACTION_MODEL_OVERRIDES` per category (also key `relationship`), UI select box
(`ui/extraction.py:101-107`) or CLI `--model`; an explicit model disables overrides for that run
(`knowledge_extraction_service.py:261`).

## 5. Prompt inventory

| Prompt | Where | Purpose | Inputs | Output contract | Version |
|---|---|---|---|---|---|
| `<category>_extraction` system (x7) | prompt_texts.py:18-34 GENERAL_RULES (12 rules) + :36-38 CONTEXT_RULES (rule 13, >= 1.1.0) + per-category purpose/identify/skeleton/missing/terminology :77-228 + ENVELOPE :55-73; rendered prompts.py:40-50 | Extract one category from one target passage | none (static per category+version) | single JSON object `{"items":[{content, sources[{passage_id, quote, role}], page_start, page_end, basis, confidence, is_uncertain, uncertainty_notes}], "notes"}` | 1.0.0, 1.1.0, 1.2.0 (latest; `EXTRACTION_PROMPT_VERSIONS` pins) |
| user message | prompts.py:52-61; intros prompt_texts.py:40-53 | Carries the data | optional book line (1.2.0), intro, `<passage ...>` blocks context-before / target / context-after | — | follows template version |
| correction message | prompt_texts.py:230-234; prompts.py:131-142 | Ask for a full corrected answer | up to 25 error messages with paths; "+ return fewer or shorter items" when truncated | same JSON | NOT versioned |
| `relationship_extraction` system | relationship_prompts.py:48-80 (types list generated from RELATIONSHIP_RULES :46) | Relationships stated by one passage between given units | — | `{"relationships":[{source_id,target_id,type,explanation,quote,confidence}],"notes"}` | 1.0.0 only |
| relationship user | relationship_prompts.py:96-114 | data | book title, `<passage id pages>`, JSON list of units (id, category, title, description <= 300 chars, in_passage) | — | — |
| connectivity ping | check.py:30,43 | "Reply with the single word: pong" | — | free text | — |

No few-shot examples anywhere: the "skeleton" is a placeholder template, not an example. Schema relation: the skeleton is
hand-written; a test (tests/test_extraction_prompts_parsing.py:49-57) checks skeleton keys are a subset of the Pydantic fields
and cover the required ones. `output_schema()` is generated from the Pydantic content model and only sent when
`structured_output == json_schema` (OpenAI family).

Prompt observations
- Good: literal/extract-only stance, explicit/inferred/mixed basis, "empty list is correct", never repair equations,
  numbers copied exactly, data-not-instructions rule, target-only rule (1.1.0+).
- Conditions: only `principle` has `conditions`/`limitations`; `concept`, `evidence`, `equation` (only `assumptions`) have no
  slot for scope conditions, so qualifiers ("for ideal gases", "in adults over 60") survive only if the model keeps them
  inside the definition/claim text.
- Inference: rule 3 permits `inferred`/`mixed` items (flagged INFO only, knowledge_extraction_service.py:726-727); for
  principles the name may be a model-made label (prompt_texts.py:115).
- Example vs principle: separate calls per category over the same passage with no cross-category awareness; nothing stops
  the same sentence becoming a concept, a principle and an evidence unit; only `principle` says "do not turn a one-off
  observation ... into a principle" (:114).
- Equations: LaTeX "ONLY when ... can be transcribed without changing it" is a judgement left to the model; the semantic
  check compares only `original_expression` with the passage (validation.py:203-215), never `latex`.
- Quotes are optional ("where possible", rule 7) — see C-03.
- `confidence` is a free self-estimate (rule 10).

---------------------------------------------------------------------------------------------------

## 6. Answers to the audit questions

### Q1 Providers
- Kinds (`model_config.py:33-38`): `openai`, `ollama`, `openai_compatible` (all -> `OpenAIChatProvider`), `anthropic`
  (raw Messages API over urllib, api version header `2023-06-01`, providers.py:212), `bedrock` (boto3 Converse).
- Interface: `LlmProvider.complete(LlmRequest) -> LlmResponse` (providers.py:75-78). Business logic never branches on the
  provider. Switching model = configuration only (JSON entry + env var), CONFIRMED by code and by
  tests/test_extraction_service.py:351-389.
- Per-provider handling: structured output only for OpenAI family; Anthropic/Bedrock forced to `none`
  (model_config.py:115-117) — no tool calling / native structured output anywhere. Max tokens key differs (providers.py:172).
  Temperature gated by `supports_temperature`; Bedrock additionally self-heals on ValidationException text matching
  (bedrock.py:98-127; regex on English error messages — brittle). Timeouts per config (urllib per-socket-operation timeout;
  botocore `read_timeout`, connect timeout left at default). No streaming. boto retries disabled (`max_attempts: 1`,
  providers.py:270) so the service owns retries.
- Finish reason normalised to `"length"`: OpenAI native, Anthropic `max_tokens` (:246), Bedrock `max_tokens` (:327).
- Error taxonomy: errors.py; HTTP mapping providers.py:120-134 (429 rate limit with Retry-After; 401/403 auth; 408/504
  timeout; >= 500 unavailable; other 4xx request rejected); AWS mapping bedrock.py:68-90.
- Rate limiting: reactive only (retry on 429/Throttling); no client-side throttle; calls are strictly sequential.

### Q2 Prompts — see section 5. Versioning: name + version stored on every execution and attempt
(`service.py:303-304,343-344`; `models/knowledge.py:187-188,266-267`). No hash and no rendered prompt text is stored (C-14).
Injection: C-05.

### Q3 Pipeline — see section 2.
- Evidence check: verbatim-after-normalisation substring (`validation.py:181`; NFKC, curly quotes/dashes folded, casefold,
  whitespace collapsed). Not fuzzy. Failure = WARNING (never a retry). Offsets computed later with exact `str.find`
  (`provenance_service.py:106-109`).
- Classification: the category is fixed by the call (one call per category); a mismatching `content.knowledge_type` is an
  error (`parsing.py:146-155`).
- Dedup: sha256 over `[type, primary passage id, normalised content JSON]` (`fingerprint.py:50-55`); lookup scoped to the
  book (`extraction_repository.py:356-360`) but, because the passage id is hashed, effectively per (passage, category).
  Then Jaccard word overlap on the body among units with the same primary passage and category: >= 0.85 duplicate,
  or same normalised title and >= 0.5 (`:374-380`). Other passages are never duplicates; same title elsewhere is only
  recorded in `metadata.same_title_as` (:312-314, :416-430).
- Relationship endpoints: UUIDs must be in the offered list (`relationship_parsing.py:93-101`), not equal, at least one
  in-passage (:115), type allowed for the two categories (:118-122); re-validated against the DB in
  `relationship_service.py:71-81`; DB composite FKs force same book (`models/knowledge.py:512-521`), unique edge :522-524.

### Q4 Provenance
Per attempt (`extraction_attempts`): number, kind (initial/correction/retry), status, outcome, validation_outcome(s),
model_configuration snapshot (JSON), configuration id, provider, model id as reported by the provider, model_version
(OpenAI `system_fingerprint`), prompt name+version, generation parameters, start/end/duration, tokens, estimated cost,
finish reason, raw response (only for non-valid attempts, truncated to 20k), provider error code/message, issues.
Per execution: same model/prompt fields, counts, summed tokens/cost, context info (requested/sent/dropped ids, token
estimate, budget), quality JSON, issues, failure code/message, notes, last raw response.
Per run: parameters, single-model snapshot, totals. Units link to run + execution.
Editing `config/llm_models.json` does NOT alter history: snapshots are `config.model_dump(mode="json")` taken at call time
(`service.py:313,342`), verified by tests/test_extraction_attempts.py:75-83 and test_knowledge_extraction_pipeline.py:296.
Gaps: rendered prompt/messages not stored; no prompt hash; cost is NULL for every shipped config; which context passages
were sent is only derivable (requested minus dropped).

### Q5 Failure handling
| Case | Behaviour | Evidence |
|---|---|---|
| Malformed JSON | `invalid_json` error -> correction turn; no repair | parsing.py:113-119 (repro) |
| Leading `{` + trailing chatter, or two objects | NOT trimmed -> `invalid_json` -> correction | parsing.py:68-71 (repro) |
| Truncated output | `truncated_response` error + "return fewer or shorter items" | service.py:157-165; prompts.py:140-141 |
| Empty output | OpenAI: `empty_response` -> correction; Anthropic/Bedrock: `ProviderResponseError` (retryable resend) | parsing.py:110-112; providers.py:236-237,317-318 |
| Wrong enum / missing field / extra content field | error with path -> correction | parsing.py:93-104 (repro) |
| Extra envelope field | silently ignored | parsing.py:32,40 (repro) |
| Invalid passage id / pages | SOURCE error -> correction | validation.py:71-81,125-152 |
| Unknown unit id / bad type / self link (relationships) | error -> correction | relationship_parsing.py:87-122 |
| Duplicate ids/items | within response: warning + stored once; relationships: kept once (info) | validation.py:249-258; relationship_parsing.py:131-135 |
| Whitespace-only quote, quote > 5000 chars, uncertainty notes > 5000 chars | UNCAUGHT pydantic error -> `unexpected_error`, attempts lost | C-01 (repro) |
| Provider timeout / 429 / 5xx | resend after backoff within the same budget | service.py:222-229 |
| Auth / 4xx | no retry, execution failed | errors.py:49-56 |
| Partial batch failure | passage/category fails alone; run continues; stop after 5 consecutive failures | knowledge_extraction_service.py:575-577 |
| Cancellation | checked before each passage / category / relationship step; cooperative; in-flight call finishes | :532,541,548 |
| Resume | repeats only pairs without a usable execution | :514-518; extraction_repository.py:263-273 |
Persisted on failure: failed execution + all attempts (with raw responses of invalid attempts) + flag on the last attempt;
no units ("all-or-nothing" per execution). Commit boundaries: one commit per execution (`extraction_repository.py:343`),
rollback-then-store-failure on storage error. No partial units observed from that path.

### Q6 Structural vs semantic
Explicitly distinguished: 4 stages (`results.py:95-99`), separate `validation_outcome(s)` on the attempt, comment
"Passing the schema is `schema_valid` and nothing more" (`validation.py:326-328`). The only semantic checks are the quote
substring and, for equations, `original_expression` substring with all whitespace removed (`validation.py:203-215`).
`SemanticValidator` Protocol (:165-168) is the extension point; nothing else implements it. `semantic_accuracy` in
`QualityAssessment` is never populated by the pipeline. Self-reported `confidence` is stored on the unit and used only
for the LOW_CONFIDENCE flag (< `extraction_low_confidence_threshold`, default 0.5) and the min-confidence on the result;
it never gates storage. `basis` and `is_uncertain` (also self-reported) drive `uncertain` status and flags.

### Q7 Re-extraction
- Default: pairs with a usable execution in any run are skipped (`finished_pairs`).
- `force=True`: model is called again; identical / near-identical units are skipped (counted as duplicates), differently
  worded ones are ADDED (flagged `potential_duplicate` only when the title matches). Nothing is superseded, versioned or
  deleted. No awareness of `review_status`: approved units stay; a reworded copy of a rejected unit is stored as a fresh
  unreviewed unit. No content-edit path exists in this subsystem (only `KnowledgeRepository.set_review`,
  knowledge_repository.py:127-135); the fingerprint is written once at insert.
- After passages are regenerated (new passage ids) nothing matches any more: C-04.

### Q8 Concurrency
No asyncio. One background thread (`ThreadPoolExecutor(max_workers=1)`), each job with its own session; LLM calls strictly
sequential (7 categories x passages, + 1 relationship call per passage). No session shared across threads (UI uses its own
`session_scope()` per interaction). Module-level mutable state: Bedrock discovery cache and omitted-field memory are
lock-protected (bedrock.py:36,97); `last_discovery_problem` is an unsynchronised global. The runner does not survive a
process restart (C-07). Cross-process guard is only the 15-minute `updated_at` heuristic.

### Q9 Layering
`app/extraction/service.py` = pure application logic for ONE call (prompt -> provider -> validate -> retry -> result DTO), no
DB, fully injectable (clock, sleep, provider factory). `app/services/knowledge_extraction_service.py` = orchestration over
many passages + persistence + provenance + flags. The split is clean and worth keeping; naming is the only confusion
("ExtractionService" vs "KnowledgeExtractionService"). Minor leaks: the orchestration layer imports the CLI module
`app.extraction.check` for `test_connection` (:33); `fit_context` is executed in both layers.
`bedrock_ranking.py`: used (sorting only), see inventory.

### Q10 Secrets
Config files hold only the NAME of the env var (`model_config.py:90-98` rejects anything that is not an identifier). Keys
read at provider creation (`model_config.py:142-151`), held on the provider instance, sent only as headers; `__repr__`
hides them (providers.py:159-160); error messages never include headers; 401/403 messages omit the response body
(providers.py:128-129). Snapshots contain `api_key_env` (the name) only — tests assert no value leaks
(tests/test_extraction_service.py:323, test_extraction_attempts.py:85, test_knowledge_extraction_pipeline.py:308).
AWS: profile name only; boto handles credentials. No key logging found. Residual: `extra_params` is snapshotted verbatim
(a secret placed there would be stored); `base_url` may be plain `http://` for a hosted key-bearing model
(model_config.py:103); `load_environment()` returns the whole `.env` + process env (incl. DATABASE_URL) as a plain dict that
is passed around (not logged).

### Q11 Tests
Strong: ~4,700 lines for this subsystem; scripted provider replaces HTTP/boto (tests/extraction_helpers.py:53-68); pipeline
tests run against a real PostgreSQL test database (tests/conftest.py:36-108). Covered: every category, retries/backoff,
truncation, auth no-retry, context trimming, snapshots immutable, no secrets, idempotent rerun, force rerun, resume,
cancel, storage failure, relationship rules, provenance verification, provider payload shapes and error mapping.
Gaps: see findings table (T-rows).

---------------------------------------------------------------------------------------------------

## 7. Findings (full list)

Priority: P0 data corruption/security now; P1 wrong or lost knowledge / lost provenance under realistic input; P2 robustness,
operability, trust; P3 minor. "Defect" = behaviour contradicts the code's own stated intent or loses data; "Enh" = optional.

| ID | Pri | Kind | Category | Status | Where | What | Why it matters |
|---|---|---|---|---|---|---|---|
| C-01 | P1 | Defect | Parsing | CONFIRMED (repro) | app/extraction/parsing.py:161,173,188 (outside the try at :139-160); surfaces at app/extraction/service.py:232; caught only at app/services/knowledge_extraction_service.py:600-602 | `_build_item` builds `SourceReference`/`Uncertainty` unguarded. A whitespace-only quote, a quote > 5000 chars or `uncertainty_notes` > 5000 chars (limits in app/knowledge/schemas.py:32-33) raises pydantic `ValidationError` out of `parse_response`. | No correction attempt; the generic handler builds `failure_result` with `attempts=[]` (service.py:421-428), so the attempt rows, raw response and token usage of calls already paid for are lost and the passage fails as `unexpected_error`. |
| C-02 | P1 | Defect | Dedup | CONFIRMED (similarity repro; storage path by reading) | app/repositories/extraction_repository.py:374-378; app/knowledge/fingerprint.py:62-71; app/knowledge/content.py:316-317 (equation body), :133-134 (method body = purpose) | Near-duplicate rule compares only `body` word SETS (Jaccard >= 0.85) and ignores the title. For equations the body is the expression: `F = m a` vs `a = F / m` = 1.00, `x + y = z` vs `z - y = x` = 1.00. Two methods with the same purpose text but different steps also collide. Applies inside one response too (units are flushed one by one, :316-317). | A distinct unit from the same passage is not stored; the only trace is an info issue `duplicate_skipped` on the execution. Silent knowledge loss, worst for equations. |
| C-03 | P1 | Design defect | Semantic validation | CONFIRMED (repro) | app/extraction/prompt_texts.py:28 (quote optional); app/extraction/validation.py:181,192-202,288-296; app/extraction/service.py:414-416; app/services/provenance_service.py:217-221,270 | An item with no quote gets only an INFO issue, `validation_status=valid`, execution `succeeded`, and `source_status=verified`. With a quote, any substring passes (a one-word quote "a" passes). No content field (definition, steps, numbers) is ever compared with the passage: an invented definition with a real quote is `valid`. | "valid"/"verified"/"succeeded" read as "checked against the book" but mean "schema ok and the passage id exists". Unsupported content reaches the knowledge base unflagged. |
| C-04 | P1 | Design defect | Idempotency | CONFIRMED in code; trigger INFERRED | app/knowledge/fingerprint.py:50-55; app/repositories/extraction_repository.py:248-261,363-373; database/models/knowledge.py:173-175,415-418; app/knowledge/schemas.py:130-131 | Identity of a unit and the skip logic are keyed on passage UUIDs. Links to passages CASCADE away and executions lose `passage_id` when passages are regenerated. After that, a new extraction re-creates every unit next to the orphaned originals (including approved ones); nothing matches by content. | Re-segmenting a document doubles the knowledge base and detaches human review from the surviving copy. (That regeneration deletes passage rows is taken from the comments and from the test name `test_regenerating_passages_keeps_the_executions`, not from the segmentation code.) |
| C-05 | P2 | Defect | Prompt injection | CONFIRMED (repro) | app/extraction/prompts.py:114 (`{passage.text}` raw; only attributes are escaped :127-128); app/extraction/relationship_prompts.py:109,112 | Passage text is interpolated unescaped between `<passage>` tags, so book text containing `</passage><passage id=... role="target">` forges structure; the relationship prompt also inserts the book title unescaped inside quotes. Mitigations present: rule 11 / rule 8, ids must be in the provided set, enums, schema. | A crafted or merely unusual book can steer extraction; forged content cites a real passage id and, per C-03, can be stored as `valid`. |
| C-06 | P2 | Defect | Job control | CONFIRMED by reading (not executed) | app/services/knowledge_extraction_service.py:72,493-500; app/repositories/extraction_repository.py:221-229; app/services/extraction_job_runner.py:56,71-74 | Cancelling a run that is still queued sets `cancelled`, but `cancelled` is a startable status and `_execute` calls `execute_run` unconditionally, so the worker later runs it in full. | User cancels, model calls (and cost) happen anyway. Reachable when a second book is queued behind a running one (single worker). |
| C-07 | P2 | Design | Job runner | CONFIRMED | app/services/extraction_job_runner.py:37; app/ui/extraction.py:42-44; app/services/knowledge_extraction_service.py:71,361,422-425 | In-process single-thread executor cached by Streamlit. A restart drops queued jobs and orphans the running one as `processing`; it blocks new runs of the book until `updated_at` is 15 min old, and the UI offers only Cancel then Resume. A `pending` orphan is reported "has not started yet" and cannot be resumed until cancelled. Liveness is inferred from `updated_at`, which only moves on commit. | Manual recovery; with a high per-model `max_retries` (up to 10) and 180 s timeouts one execution can exceed 15 min, after which a second run of the same book is allowed while the first is alive. |
| C-08 | P2 | Defect | Error isolation | CONFIRMED by reading | app/services/knowledge_extraction_service.py:597 (`preparer.prepare`), :621-622 and :754-779 (`_keep_unread_equations`), :566-570 | These run outside the per-pair try blocks. Any exception (e.g. `PassageInput` requires non-empty text, app/extraction/results.py:38; equation capture; DB error) propagates to the run-level handler, which fails the whole run and re-raises. | Contradicts the module contract "a failed passage never ends the run" (:16). |
| C-09 | P2 | Design | Truncation | CONFIRMED | app/extraction/prompts.py:140-141; app/extraction/service.py:244-248 | On `finish_reason == length` the correction asks the model to "Return fewer or shorter items". If the retry then validates, the result is `succeeded` with no warning that content was dropped to fit. No passage splitting, no higher output budget. | Dense passages lose knowledge silently; only the earlier attempt row shows it. |
| C-10 | P2 | Defect | Quote verification | CONFIRMED (repro) | app/extraction/validation.py:37-40 vs app/services/provenance_service.py:39-40,271 vs :106-109 vs app/extraction/relationship_parsing.py:23-24 | Four different normalisations. A quote differing only in curly/straight apostrophes passes extraction (no warning) and is then flagged `source_quote_mismatch` by provenance, which downgrades the unit to `uncertain`/`invalid source` (provenance_service.py:220-223). Offsets use exact `str.find`, so a quote that crosses a line break (model writes a space) gets no `quote_start/quote_end`. | Contradictory records for the same unit; offsets missing in the common PDF case, so highlighting the evidence is unreliable. |
| C-11 | P2 | Design | Relationship evidence | CONFIRMED | app/extraction/relationship_parsing.py:124; app/services/relationship_service.py:113-116 | A relationship becomes `extracted` (evidence-backed, not flagged) if its quote is any substring of the passage; the quote need not mention either unit. | "extracted" overstates the check; a trivial quote bypasses the `ai_suggested` review path. |
| C-12 | P2 | Defect | Performance / availability | CONFIRMED (crash part INFERRED) | app/extraction/settings.py:58-66; app/extraction/bedrock.py:201-229 (failures not cached :217-225); app/ui/extraction.py:29,47-48,72,288-290; app/extraction/model_config.py:180-182 | Every `create_extraction_service` call performs Bedrock discovery; the UI builds a service on each render and on each 2-second status poll. Success is cached 10 min, failure is not, so with AWS_PROFILE set and SSO expired every poll does STS + list calls. If `EXTRACTION_MODEL_ID` names a Bedrock model and discovery fails, the registry constructor raises `ModelConfigError`; the page only catches `SQLAlchemyError` (:76). | Sluggish UI and (INFERRED) an unhandled exception page when SSO has expired. |
| C-13 | P2 | Design | Review awareness | CONFIRMED | app/repositories/extraction_repository.py:348-381; app/services/relationship_extraction.py:86-98 | Duplicate detection and relationship candidate selection ignore `review_status`. A forced re-run can add a reworded copy of a rejected unit; rejected units are offered as relationship endpoints. | Human decisions are not respected by later runs. |
| C-14 | P2 | Gap | Provenance | CONFIRMED | app/extraction/service.py:303-304; database/models/knowledge.py:187-188,266-267; app/extraction/relationship_prompts.py:46,64; app/extraction/prompt_texts.py:230; tests/test_extraction_prompts_parsing.py:243-249 | Only prompt name+version are stored; no hash, no rendered text. Immutability of a released version is convention (the test only checks that "13." is absent from 1.0.0). The relationship system prompt is generated from `RELATIONSHIP_RULES` descriptions, so editing a rule description changes `relationship_extraction@1.0.0`; the correction message has no version. | A stored execution cannot be proven to match the prompt text in the repository; exact reproduction needs re-rendering. |
| C-15 | P2 | Gap | Cross-passage duplicates | CONFIRMED | app/repositories/extraction_repository.py:353,416-430; app/config.py:83 (12% passage overlap) | Same knowledge from different passages is never merged by design; with overlapping passages and 1 neighbour of context the same concept is routinely stored several times, linked only by `metadata.same_title_as`. | Knowledge base is occurrence-level, not concept-level; no canonicalisation step exists (not found). |
| C-16 | P2 | Risk | Ollama context | INFERRED | app/extraction/providers.py:166-186; config/llm_models.json:9,14 | `context_window: 8192` is used for the local fit estimate but nothing sets the server's context length (no `num_ctx`/options in the payload). | If the model is served with a smaller window the server may truncate the prompt silently; the note in the JSON acknowledges the dependency. Not verified against Ollama. |
| C-17 | P3 | Design | Resume | CONFIRMED | app/services/knowledge_extraction_service.py:505 | Resume resolves the model from the current registry (and current default/overrides when `requested_model_id` is null), not from `run.model_snapshot`. | A resumed run may continue with different parameters or a different model; executions still record the truth, the run header does not. |
| C-18 | P3 | Gap | Cost | CONFIRMED | config/llm_models.json:27-28; app/extraction/bedrock.py:189-196; app/extraction/service.py:289-295 | Prices are null for every shipped model and absent for discovered Bedrock models, so `estimated_cost_usd` is always NULL. `bedrock_ranking` prices are for sorting only. | Cost reporting exists in schema and UI but is empty out of the box. |
| C-19 | P3 | Gap | Bedrock limits | CONFIRMED | app/extraction/bedrock.py:189-196; app/extraction/context.py:27-28,57 | Discovered models have `context_window=None`: no fit check, default 4096 output tokens. | Oversized prompts are found only by a provider 4xx (non-retryable). |
| C-20 | P3 | Defect | JSON location | CONFIRMED (repro) | app/extraction/parsing.py:68-71 | When the answer starts with `{` nothing is trimmed, so `{...} trailing text` or two concatenated objects are `invalid_json`. | One wasted correction call; recovers. |
| C-21 | P3 | Inconsistency | Parsing | CONFIRMED (repro) | app/extraction/parsing.py:3,32,40 | Envelope-level unknown fields are ignored (`extra="ignore"`) and numeric strings are coerced, while the docstring says "Nothing is dropped silently". | Harmless today; contradicts the stated contract. |
| C-22 | P3 | Design | Backoff | CONFIRMED | app/extraction/service.py:268-270; app/extraction/bedrock.py:75 | `Retry-After` is capped at `max_backoff_seconds` (30 s); no jitter; Bedrock throttling carries no retry-after; `ServiceQuotaExceededException` is treated as retryable. | Long provider cool-downs burn the retry budget. |
| C-23 | P3 | Risk | Correction turn | INFERRED | app/extraction/service.py:246 | A whitespace-only answer is echoed back as an assistant message in the correction turn. | Providers that reject blank assistant text would answer 400 (non-retryable) instead of retrying. Not verified against a provider. |
| C-24 | P3 | Defect | Relationship step | CONFIRMED by reading | app/services/knowledge_extraction_service.py:785-792 | An exception while storing relationships is rolled back with no execution row; attempts/tokens of the call are lost and the passage still ends `completed`. | Lost provenance for a paid call; passage looks clean. |
| C-25 | P3 | Gap | Integrity | CONFIRMED | database/models/knowledge.py:385 | The fingerprint index is not unique; dedup is check-then-insert. | Safe only while a single worker runs per book; no DB backstop. |
| C-26 | P3 | Defect | Cancellation bookkeeping | CONFIRMED by reading | app/services/knowledge_extraction_service.py:535,541-542,548-549 | Returning on cancel after `start_passage` leaves that passage record `processing`. | Cosmetic; resume handles it. |
| C-27 | P3 | Docs | Drift | CONFIRMED | README.md:460; database/models/knowledge.py:209,319 | README lists relationship type `explains` and origin `system` (do not exist); model comment cites `app.services.knowledge_fingerprint` (module is `app/knowledge/fingerprint.py`); `raw_response` comment says "truncated" but the last response is stored whole (service.py:231,186). | Misleads maintainers. |
| C-28 | P3 | Cleanup | Dead / duplicated code | CONFIRMED (grep over app/ and tools/) | app/extraction/results.py:249-264 (`run_fields`); app/extraction/prompts.py:52-54 (unused kwargs); app/extraction/results.py:128 (`semantic_accuracy` never set); app/repositories/extraction_repository.py:603 (unused `passages_processed`); app/services/context_preparation.py:74-82 + app/extraction/service.py:133-136 (fit computed twice); database/models/knowledge.py:696-730 (`EquationReconstruction` never written) | Unused members and a duplicated context-fit pass. | Noise only. |
| C-29 | P3 | Secrets hygiene | Config | CONFIRMED | app/extraction/model_config.py:72,103,139-140 | `extra_params` is snapshotted verbatim into the database; `base_url` accepts `http://` for hosted key-bearing models. | Only matters if an operator misconfigures. |
| C-30 | — | Enh | Throughput | CONFIRMED | app/services/knowledge_extraction_service.py:531-553 | 7 sequential calls per passage, each resending the same passage and a ~4.7k-char system prompt; no batching, parallelism or provider prompt caching. | Cost/latency only. |
| C-31 | — | Enh | Structured output | CONFIRMED | app/extraction/model_config.py:115-117; app/extraction/providers.py:179-182 | Anthropic/Bedrock are prompt-only; OpenAI `json_schema` is sent without `strict`. | More correction turns than necessary. |
| C-32 | — | UNKNOWN | Env docs | UNKNOWN | .env.example | Could not be read (permission denied). | — |

Test gaps (T)
| ID | Pri | Where | Gap |
|---|---|---|---|
| T-1 | P1 | tests/test_extraction_prompts_parsing.py | No test feeds a whitespace-only / over-long quote or over-long uncertainty notes (C-01). |
| T-2 | P1 | tests/test_knowledge_extraction_pipeline.py:458-473 | Dedup tests use concepts only; no test with two distinct equations/methods from one passage (C-02). |
| T-3 | P2 | tests/test_extraction_job_runner.py:40-77 | Three tests; none cancels a queued run or simulates a restart (C-06, C-07). |
| T-4 | P2 | tests/test_extraction_prompts_parsing.py:65-70 | No test with `</passage>` or tag-like text inside a passage (C-05). |
| T-5 | P2 | tests/test_extraction_prompts_parsing.py:243-249 | No golden/hash test pinning released prompt texts (C-14). |
| T-6 | P2 | tests/test_knowledge_extraction_pipeline.py:615-624 | Regenerated passages: only checks executions survive; no re-extraction afterwards (C-04). |
| T-7 | P3 | tests/test_provenance.py:201-215; tests/test_extraction_prompts_parsing.py:224 | Quote normalisation is tested per module; nothing asserts the two agree (C-10). |
| T-8 | P3 | tests/extraction_helpers.py:53-68 | All LLM behaviour is scripted; there is no recorded-response (contract) test per real provider, so payload shape is only as right as the hand-written expectations. |

---------------------------------------------------------------------------------------------------

## 8. Done well — keep

- Provider isolation behind one two-type interface with an injectable transport (providers.py:75-88); adding a provider is one class.
- Error taxonomy with explicit `retryable` (errors.py) and a single bounded retry budget shared by transport and validation failures.
- Immutable configuration snapshots on every attempt and execution; config objects are frozen Pydantic models.
- API keys by env-var NAME only, validated (model_config.py:90-98); nothing secret in snapshots; tests assert it.
- All-or-nothing per execution with a single commit and a rollback-then-record-failure path (extraction_repository.py:277-344; knowledge_extraction_service.py:605-620).
- Explicit separation of call status from validation outcome, and of structural / source / semantic / quality stages.
- Hard source checks: cited passage ids and page ranges must come from the input (validation.py:54-159); pages are never invented.
- Target passage never truncated; dropped context is recorded and flagged (context.py; CONTEXT_REDUCED).
- Truncation detected uniformly across three provider families.
- Equation honesty model (`extraction_status`, no reconstruction, incomplete can never be `valid`: schemas.py:116-125).
- Relationship endpoint validation plus DB-level same-book composite FKs and unique edge.
- Resume design with per-passage records and "repeat only what failed".
- Test suite breadth, real-PostgreSQL pipeline tests, no network in tests.
