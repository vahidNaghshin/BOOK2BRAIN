# D — Database schema, migrations, repositories, transactions, data integrity

Read-only audit. Nothing was executed against the database, alembic, pytest or an LLM. All statements are from reading code unless marked INFERRED.
Paths are relative to the repo root.

Files read in full: `database/connection.py`, `database/models/*.py` (8 files), `database/init/01-pgvector.sql`, `database/migrations/env.py`, all 10 files in `database/migrations/versions/`, `alembic.ini` (non-comment lines), `docker-compose.yml`, all 9 `app/repositories/*.py`, `app/services/{integrity,review_flag,knowledge,book,library}_service.py`, `app/schemas.py`, `tools/check_migrations_on_copy.py`, `tests/conftest.py`.
Read in part (targeted line ranges / grep): `app/services/document_service.py` 95-180, `relationship_service.py` 95-195, `provenance_service.py` 205-232, `knowledge_extraction_service.py` 355-395 and 552-594, `app/knowledge/fingerprint.py` (signatures), `app/knowledge/records.py` (signatures), `app/evaluation/runner.py` 180-200 and 330-346, tests (names and fixtures only).

---

## 1. Schema reference (22 tables + alembic_version)

Conventions that apply to every table:
- PKs are `uuid` generated in Python (`uuid.uuid4`, `database/models/base.py:25`); no server default for ids.
- All timestamps are `timestamptz`, `server_default now()`; `updated_at` is maintained by SQLAlchemy `onupdate` only (`base.py:32-37`), there is no DB trigger.
- No PostgreSQL ENUM types exist. Every "enum" is `varchar` + a CHECK constraint (or nothing, see node_type / kind).
- Every JSON column is `JSONB`.
- Constraint naming convention in `base.py:7-13` (`ck_<table>_<name>`, `fk_<table>_<col>_<reftable>`, ...).
- No row-version / optimistic-lock column on any table. The only "versioning" columns are `knowledge_units.schema_version` (content schema), `prompt_version`, `model_version`.
- No soft-delete column on any table.
- No `vector` column on any table.

### books (`database/models/book.py`)
| column | type | null | default |
|---|---|---|---|
| id | uuid PK | no | py uuid4 |
| title | varchar(500) | no | |
| subtitle | varchar(500) | yes | |
| author | varchar(500) | yes | |
| description | text | yes | |
| language | varchar(64) | yes | |
| publisher | varchar(500) | yes | |
| publication_year | int | yes | |
| isbn | varchar(20) | yes | |
| created_at / updated_at | timestamptz | no | now() |

- CHECK `publication_year IS NULL OR 1000..2200`.
- UNIQUE index `uq_books_title_author` on `(lower(title), lower(coalesce(author,'')))`.
- Index `ix_books_isbn` (not unique, by design).

### documents (`document.py`)
| column | type | null | default |
|---|---|---|---|
| id | uuid PK | no | |
| book_id | uuid FK books.id **CASCADE** | no | |
| original_filename | varchar(255) | no | |
| stored_filename | varchar(255) | no | |
| file_path | varchar(1024) UNIQUE | no | |
| file_format | varchar(16) | no | (no CHECK) |
| mime_type | varchar(255) | no | |
| file_size | bigint | no | |
| sha256_hash | varchar(64) | no | |
| processing_status | varchar(20) | no | 'uploaded' |
| created_at / updated_at | timestamptz | no | now() |

- CHECK `file_size > 0`; CHECK processing_status IN ('uploaded','pending','processing','completed','failed').
- Indexes: `ix_documents_book_id`, `ix_documents_processing_status`, UNIQUE `ix_documents_sha256_hash` (global: one file can belong to only one book).

### processing_runs (`processing.py:70-140`)
id; document_id FK documents **CASCADE** (idx); status varchar(20) default 'pending' (idx) CHECK IN ('pending','processing','completed','failed'); stage varchar(30) NULL CHECK IN the 12 ProcessingStage values ('document_registration','parsing','ocr','normalizing','text_extraction','equation_extraction','structural_detection','paragraph_identification','passage_segmentation','persistence','validation','completed'); progress_current int NULL; progress_total int NULL; started_at, completed_at timestamptz NULL; error_message text NULL; result_summary JSONB NULL; equation_status varchar(30) default 'not_started' CHECK IN ('not_started','processing','completed','completed_with_warnings','failed','unavailable'); equation_summary JSONB NULL; retry_count int default 0 CHECK >= 0; text_completed_at timestamptz NULL; stage_results JSONB NULL; created_at, updated_at.
- Index `ix_processing_runs_document_created (document_id, created_at)`.
- No DB constraint for "at most one active run per document" (enforced in code with `SELECT ... FOR UPDATE` on the document, `processing_repository.py:26-28`).

### processing_errors (`processing.py:143-165`)
id; document_id FK documents **CASCADE** (idx); processing_run_id FK processing_runs **SET NULL** (idx) NULL; error_type varchar(255); stage varchar(30) NULL (no CHECK); retry_attempt int default 0; error_message text; details JSONB NULL; created_at.

### extracted_blocks (`extracted_block.py`)
id; document_id FK documents **CASCADE**; sequence_number int CHECK >= 0; block_type varchar(20) CHECK IN ('paragraph','heading','table','list','caption','equation','other'); text text; raw_text text NULL; page_number int NULL CHECK >= 1; section_title varchar(1000) NULL; source_location JSONB NULL; metadata JSONB NULL (attr `block_metadata`); created_at (no updated_at).
- UNIQUE (document_id, sequence_number); index (document_id, page_number).

### equations (`equation.py`)
id; document_id FK documents **CASCADE**; extracted_block_id FK extracted_blocks **SET NULL** (idx) NULL; sequence_number int CHECK >= 0; identity_hash varchar(64); latex text NOT NULL; original_latex text NULL; plain_text text NULL; equation_type varchar(20) (py default 'unknown', no server default) CHECK IN ('inline','display','numbered','unknown'); equation_category varchar(100) NULL; equation_number varchar(50) NULL (idx); page_number int NULL CHECK >= 1; section_title varchar(1000) NULL; surrounding_text text NULL; source_location JSONB NULL; bounding_box JSONB NULL; crop_reference varchar(1024) NULL; extraction_method varchar(50); confidence float NULL CHECK 0..1; validation_status varchar(20) (py default 'pending', no server default) (idx) CHECK IN ('pending','valid','uncertain','invalid'); validation_warnings JSONB NULL; metadata JSONB NULL (attr `equation_metadata`); created_at (no updated_at).
- UNIQUE (document_id, sequence_number); UNIQUE (document_id, identity_hash); index (document_id, page_number).

### structural_nodes (`structure.py:40-97`)
id; book_id FK books **CASCADE** (idx); document_id FK documents **CASCADE**; parent_id FK structural_nodes **CASCADE** (idx) NULL; node_type varchar(40) (**no CHECK**, deliberate); title varchar(1000); original_title varchar(1000) NULL; number varchar(50) NULL; level int CHECK >= 0; sequence int CHECK >= 0; page_start int NULL CHECK >= 1; page_end int NULL CHECK page_end >= page_start; start_offset, end_offset int NULL (no CHECK); confidence float NULL CHECK 0..1; metadata JSONB NULL (attr `node_metadata`); created_at, updated_at.
- UNIQUE (document_id, sequence); indexes (document_id, node_type), (document_id, parent_id).

### paragraphs (`structure.py:100-136`)
id; book_id FK books **CASCADE** (idx); document_id FK documents **CASCADE**; structural_node_id FK structural_nodes **CASCADE**; sequence int; document_sequence int; kind varchar(20) (py default 'paragraph'; **no CHECK**, no server default); text text; page_start, page_end int NULL (CHECKs as nodes); page_status varchar(10) (py default 'unknown') CHECK IN ('exact','partial','unknown'); start_offset, end_offset int NULL; metadata JSONB NULL (attr `source_metadata`); created_at, updated_at.
- UNIQUE (structural_node_id, sequence); UNIQUE (document_id, document_sequence).

### passages (`structure.py:139-183`)
id; book_id FK books **CASCADE** (idx); document_id FK documents **CASCADE**; structural_node_id FK structural_nodes **CASCADE**; text text; sequence int; document_sequence int; page_start/page_end int NULL (CHECKs); page_status varchar(10) CHECK; token_count int CHECK >= 0; start_offset, end_offset int NULL; metadata JSONB NULL (attr `passage_metadata`); created_at, updated_at.
- UNIQUE (structural_node_id, sequence); UNIQUE (document_id, document_sequence).

### passage_paragraphs (`structure.py:186-216`) — ordered M:N passage↔paragraph
PK (passage_id, position); passage_id FK passages **CASCADE**; position int CHECK >= 0; paragraph_id FK paragraphs **CASCADE** (idx); is_overlap bool default false; text_start, text_end int NULL CHECK text_end > text_start. No timestamps.

### structure_analyses (`structure.py:219-260`) — one row per document
id; document_id FK documents **CASCADE** UNIQUE; structure_status varchar(20) NULL CHECK IN ('completed','failed'); structure_error text; structure_detected_at; structure_summary JSONB; structure_issues JSONB; passage_status varchar(20) NULL CHECK IN ('completed','failed'); passage_error; passage_generated_at; passage_config JSONB; passage_summary JSONB; passage_issues JSONB; created_at, updated_at.

### extraction_runs (`knowledge.py:75-156`)
id; book_id FK books **CASCADE**; document_id FK documents **CASCADE** (idx) NULL; structural_node_id FK structural_nodes **SET NULL** NULL (**no index**); status varchar(20) default 'pending' CHECK IN ('pending','processing','completed','needs_review','failed','cancelled'); passages_processed, units_extracted, failure_count int default 0 (CHECK >= 0); model_name varchar(200) NULL; prompt_version varchar(100) NULL; parameters JSONB NULL; started_at, completed_at NULL (CHECK completed >= started); error_code varchar(100); error_message text; error_details JSONB; scope_type varchar(20) NULL CHECK IN ('book','document','chapter','section'); model_configuration_id varchar(100) NULL (no FK: configs live in a file); provider varchar(50) NULL; **model_snapshot JSONB NULL**; total_passages, needs_review_count, skipped_count, duplicate_count, relationships_extracted, attempt_count, retry_count, validation_failure_count int default 0 (CHECK >= 0); input_tokens, output_tokens bigint NULL; estimated_cost_usd float NULL; created_at, updated_at.
- Index (book_id, status).

### extraction_executions (`knowledge.py:159-231`) — one passage x one category (or 'relationship')
id; extraction_run_id FK extraction_runs **CASCADE** (idx); passage_id FK passages **SET NULL** (idx) NULL; knowledge_type varchar(20) CHECK IN (7 knowledge types + 'relationship'); status varchar(20) CHECK IN ('succeeded','needs_review','failed'); needs_review bool default false; review_reasons JSONB default '[]'; items_extracted int default 0; model_configuration_id varchar(100); provider varchar(50); model_id varchar(200); model_version varchar(100); **model_configuration JSONB** (snapshot); prompt_name varchar(100); prompt_version varchar(50); generation_parameters JSONB default '{}'; started_at, completed_at NOT NULL (CHECK completed >= started); duration_ms, attempt_count, retry_count, validation_failures int default 0 (CHECK >= 0); input_tokens, output_tokens bigint; estimated_cost_usd float; context_passages_dropped JSONB default '[]'; context JSONB NULL; quality JSONB NULL; issues JSONB default '[]'; failure_code varchar(100); failure_message text; notes text; raw_response text; created_at, updated_at.
- CHECK `status <> 'failed' OR needs_review`. Index (passage_id, knowledge_type).

### extraction_attempts (`knowledge.py:234-291`) — one model call
id; execution_id FK extraction_executions **CASCADE** (idx); extraction_run_id FK extraction_runs **CASCADE** (idx) NULL (denormalised); passage_id FK passages **SET NULL** (idx) NULL (denormalised); attempt_number int CHECK >= 1; kind varchar(20) CHECK IN ('initial','correction','retry'); status varchar(20) default 'completed' CHECK IN ('completed','provider_error'); outcome varchar(20) CHECK IN ('valid','invalid','provider_error') (legacy, kept); validation_outcome varchar(30) default 'not_validated' CHECK IN ('schema_valid','schema_invalid','source_invalid','semantic_concerns','unsupported_content','duplicate','needs_review','not_validated'); validation_outcomes JSONB default '[]'; **model_configuration JSONB** NULL; model_configuration_id varchar(100) NOT NULL; provider varchar(50) NOT NULL; model_id varchar(200) NOT NULL; model_version varchar(100) NULL; prompt_name varchar(100) NOT NULL; prompt_version varchar(50) NOT NULL; generation_parameters JSONB default '{}'; started_at, completed_at NOT NULL (CHECK); duration_ms int default 0; input_tokens, output_tokens bigint; estimated_cost_usd float; finish_reason varchar(50); raw_response text; provider_error_code varchar(100); provider_error text; issues JSONB default '[]'; created_at, updated_at.
- UNIQUE (execution_id, attempt_number).

### extraction_passage_records (`knowledge.py:555-593`) — per-run per-passage progress
id; extraction_run_id FK extraction_runs **CASCADE**; passage_id FK passages **SET NULL** (idx) NULL; document_sequence int default 0; status varchar(15) default 'pending' CHECK IN ('pending','processing','completed','failed','needs_review'); execution_count, attempt_count, retry_count, validation_failures, units_extracted int default 0 (CHECK >= 0); started_at, completed_at NULL (CHECK); error_code varchar(100); error_message text; created_at, updated_at.
- UNIQUE (extraction_run_id, passage_id); index (extraction_run_id, status).

### knowledge_units (`knowledge.py:294-404`)
id; book_id FK books **CASCADE**; document_id FK documents **CASCADE** (idx); extraction_run_id FK extraction_runs **SET NULL** (idx) NULL; extraction_execution_id FK extraction_executions **SET NULL** (idx) NULL; content_fingerprint varchar(64) NULL; origin varchar(20) default 'ai_extracted' CHECK IN ('ai_extracted','ai_interpretation','ai_reconstructed','source_derived','human'); source_status varchar(20) default 'unverified' CHECK IN ('unverified','verified','invalid'); source_snapshot JSONB default '[]'; chapter_node_id FK structural_nodes **SET NULL** (idx) NULL; section_node_id FK structural_nodes **SET NULL** (idx) NULL; equation_id FK equations **SET NULL** (idx) NULL; knowledge_type varchar(20) CHECK IN ('concept','principle','method','framework','evidence','example','equation'); title varchar(500) CHECK not blank; content text CHECK not blank; summary text NULL; details JSONB NOT NULL CHECK jsonb_typeof = 'object'; schema_version int default 1 CHECK >= 1; page_start, page_end int NULL (CHECKs); page_status varchar(10) default 'unknown' CHECK; confidence float NULL CHECK 0..1; is_uncertain bool default false; uncertainty_notes text NULL CHECK `uncertainty_notes IS NULL OR is_uncertain`; validation_status varchar(20) default 'pending' CHECK IN ('pending','valid','uncertain','invalid'); **review_status varchar(20) default 'unreviewed' CHECK IN ('unreviewed','approved','rejected','needs_changes')**; metadata JSONB NOT NULL default '{}' (attr `unit_metadata`); created_at, updated_at.
- CHECK `equation_id IS NULL OR knowledge_type = 'equation'`.
- UNIQUE (id, book_id) (target of the composite FK from relationships).
- Indexes (book_id, knowledge_type), (book_id, review_status), (book_id, content_fingerprint) **non-unique**, (book_id, source_status).

### knowledge_unit_passages (`knowledge.py:407-458`) — evidence / source links
PK (knowledge_unit_id, passage_id); knowledge_unit_id FK knowledge_units **CASCADE**; passage_id FK passages **CASCADE** (idx); position int CHECK >= 0; role varchar(10) default 'supporting' CHECK IN ('primary','supporting'); quote text NULL; reference_type varchar(10) default 'text' CHECK IN ('text','equation','figure','table','other'); structural_node_id FK structural_nodes **SET NULL** (idx) NULL; page_start, page_end int NULL (CHECKs); quote_start, quote_end int NULL CHECK both-or-neither, start >= 0, end > start (character offsets inside the passage text); location JSONB NULL; verification_status varchar(10) default 'unverified' CHECK IN ('unverified','verified','invalid'); verification_issues JSONB default '[]'; verified_at timestamptz NULL. No created_at.
- UNIQUE (knowledge_unit_id, position); partial UNIQUE index `uq_knowledge_unit_passages_primary (knowledge_unit_id) WHERE role='primary'`.

### knowledge_relationships (`knowledge.py:461-531`)
id; book_id uuid (idx); source_unit_id uuid; target_unit_id uuid (idx); composite FK (source_unit_id, book_id) → knowledge_units(id, book_id) **CASCADE**; composite FK (target_unit_id, book_id) → knowledge_units(id, book_id) **CASCADE**; relationship_type varchar(20) CHECK IN ('supports','illustrates','implements','describes','part_of','depends_on','contradicts','related_to','derived_from','example_of','applies_to'); explanation text; confidence float CHECK 0..1; extraction_run_id FK extraction_runs **SET NULL** (idx); extraction_execution_id FK extraction_executions **SET NULL** (idx); origin varchar(15) default 'manual' CHECK IN ('extracted','ai_suggested','manual'); review_status varchar(15) default 'unreviewed' CHECK IN REVIEW_STATUSES; evidence_quote text; created_at (no updated_at).
- UNIQUE (source_unit_id, target_unit_id, relationship_type); CHECK source <> target; index (book_id, origin).
- book_id has no direct FK to books; it is only constrained through the composite FKs.

### knowledge_relationship_passages (`knowledge.py:534-552`)
PK (relationship_id, passage_id); relationship_id FK knowledge_relationships **CASCADE**; passage_id FK passages **CASCADE** (idx); position int CHECK >= 0; UNIQUE (relationship_id, position).

### review_flags (`knowledge.py:596-653`)
id; book_id FK books **CASCADE** (idx); knowledge_unit_id FK knowledge_units **CASCADE** (idx) NULL; extraction_attempt_id FK extraction_attempts **CASCADE** (idx) NULL; relationship_id FK knowledge_relationships **CASCADE** (idx) NULL; extraction_run_id FK extraction_runs **SET NULL** (idx) NULL; code varchar(50) CHECK IN (17 codes: invalid_source_reference, source_quote_mismatch, page_inconsistent, no_source, incomplete_equation, ambiguous_equation, equation_needs_review, low_confidence, uncertain_extraction, inferred_content, unsupported_claim, potential_duplicate, repeated_validation_failure, unresolved_extraction_error, ai_suggested_relationship, context_reduced, source_outside_target); severity varchar(10) default 'warning' CHECK IN ('info','warning','error'); message text; details JSONB default '{}'; dedupe_key varchar(200) default ''; raised_by varchar(10) default 'system' CHECK IN ('system','model','human'); status varchar(10) default 'open' CHECK IN ('open','resolved','dismissed'); created_at; resolved_at NULL; resolution_note text NULL.
- CHECK `num_nonnulls(knowledge_unit_id, extraction_attempt_id, relationship_id) = 1`; CHECK `(status='open') = (resolved_at IS NULL)`.
- Three partial UNIQUE indexes (target, code, dedupe_key) WHERE status='open'; index (book_id, status).
- No `resolved_by` column. No updated_at.

### equation_sources (`knowledge.py:656-693`) — 1:1 with an equation knowledge unit
PK knowledge_unit_id FK knowledge_units **CASCADE**; equation_id FK equations **SET NULL** (idx); passage_id FK passages **SET NULL** (idx); structural_node_id FK structural_nodes **SET NULL** (**no index**); page_start, page_end int; original_text text; source_latex text; image_reference varchar(1024); source_location JSONB; surrounding_text, context_before, context_after text; capture_status varchar(15) CHECK IN ('complete','incomplete','ambiguous','image_only','text_only','needs_review'); capture_notes JSONB default '[]'; created_at. Index on capture_status.

### equation_reconstructions (`knowledge.py:696-730`) — placeholder, "Nothing writes here yet" (docstring line 699)
id; knowledge_unit_id FK knowledge_units **CASCADE** (idx); reconstructed_expression, reconstructed_latex text (CHECK at least one); confidence float CHECK; model_configuration_id, provider, model_id, model_version, prompt_name, prompt_version; generation_parameters JSONB default '{}'; math_validation_status varchar(15) default 'not_validated' CHECK IN ('not_validated','valid','invalid','inconclusive'); review_status varchar(15) default 'unreviewed' CHECK; created_at.

---

## 2. ER diagram (actual schema)

```mermaid
erDiagram
    books ||--o{ documents : "book_id CASCADE"
    books ||--o{ structural_nodes : "book_id CASCADE"
    books ||--o{ paragraphs : "book_id CASCADE"
    books ||--o{ passages : "book_id CASCADE"
    books ||--o{ extraction_runs : "book_id CASCADE"
    books ||--o{ knowledge_units : "book_id CASCADE"
    books ||--o{ review_flags : "book_id CASCADE"

    documents ||--o{ processing_runs : "CASCADE"
    documents ||--o{ processing_errors : "CASCADE"
    processing_runs ||--o{ processing_errors : "SET NULL"
    documents ||--o{ extracted_blocks : "CASCADE"
    documents ||--o{ equations : "CASCADE"
    extracted_blocks ||--o{ equations : "SET NULL"
    documents ||--o{ structural_nodes : "CASCADE"
    documents ||--o| structure_analyses : "CASCADE unique"
    documents ||--o{ paragraphs : "CASCADE"
    documents ||--o{ passages : "CASCADE"
    documents ||--o{ extraction_runs : "CASCADE nullable"
    documents ||--o{ knowledge_units : "CASCADE"

    structural_nodes ||--o{ structural_nodes : "parent_id CASCADE"
    structural_nodes ||--o{ paragraphs : "CASCADE"
    structural_nodes ||--o{ passages : "CASCADE"
    structural_nodes ||--o{ extraction_runs : "SET NULL"
    structural_nodes ||--o{ knowledge_units : "chapter_node_id SET NULL"
    structural_nodes ||--o{ knowledge_units : "section_node_id SET NULL"
    structural_nodes ||--o{ knowledge_unit_passages : "SET NULL"
    structural_nodes ||--o{ equation_sources : "SET NULL"

    passages ||--o{ passage_paragraphs : "CASCADE"
    paragraphs ||--o{ passage_paragraphs : "CASCADE"
    passages ||--o{ knowledge_unit_passages : "CASCADE"
    passages ||--o{ knowledge_relationship_passages : "CASCADE"
    passages ||--o{ extraction_executions : "SET NULL"
    passages ||--o{ extraction_attempts : "SET NULL"
    passages ||--o{ extraction_passage_records : "SET NULL"
    passages ||--o{ equation_sources : "SET NULL"

    extraction_runs ||--o{ extraction_executions : "CASCADE"
    extraction_runs ||--o{ extraction_attempts : "CASCADE"
    extraction_runs ||--o{ extraction_passage_records : "CASCADE"
    extraction_runs ||--o{ knowledge_units : "SET NULL"
    extraction_runs ||--o{ knowledge_relationships : "SET NULL"
    extraction_runs ||--o{ review_flags : "SET NULL"
    extraction_executions ||--o{ extraction_attempts : "CASCADE"
    extraction_executions ||--o{ knowledge_units : "SET NULL"
    extraction_executions ||--o{ knowledge_relationships : "SET NULL"

    knowledge_units ||--o{ knowledge_unit_passages : "CASCADE"
    knowledge_units ||--o{ knowledge_relationships : "source_unit_id+book_id CASCADE"
    knowledge_units ||--o{ knowledge_relationships : "target_unit_id+book_id CASCADE"
    knowledge_units ||--o| equation_sources : "CASCADE pk"
    knowledge_units ||--o{ equation_reconstructions : "CASCADE"
    knowledge_units ||--o{ review_flags : "CASCADE"
    equations ||--o{ knowledge_units : "equation_id SET NULL"
    equations ||--o{ equation_sources : "SET NULL"
    knowledge_relationships ||--o{ knowledge_relationship_passages : "CASCADE"
    knowledge_relationships ||--o{ review_flags : "CASCADE"
    extraction_attempts ||--o{ review_flags : "CASCADE"

    books {
        uuid id PK
        varchar title
        varchar author
        varchar isbn
        int publication_year
        timestamptz created_at
        timestamptz updated_at
    }
    documents {
        uuid id PK
        uuid book_id FK
        varchar file_path UK
        varchar sha256_hash UK
        varchar file_format
        bigint file_size
        varchar processing_status
    }
    processing_runs {
        uuid id PK
        uuid document_id FK
        varchar status
        varchar stage
        varchar equation_status
        int retry_count
        jsonb result_summary
        jsonb stage_results
        timestamptz text_completed_at
    }
    processing_errors {
        uuid id PK
        uuid document_id FK
        uuid processing_run_id FK
        varchar error_type
        varchar stage
        jsonb details
    }
    extracted_blocks {
        uuid id PK
        uuid document_id FK
        int sequence_number
        varchar block_type
        text text
        int page_number
        jsonb source_location
    }
    equations {
        uuid id PK
        uuid document_id FK
        uuid extracted_block_id FK
        int sequence_number
        varchar identity_hash
        text latex
        varchar validation_status
        varchar crop_reference
    }
    structural_nodes {
        uuid id PK
        uuid book_id FK
        uuid document_id FK
        uuid parent_id FK
        varchar node_type
        varchar title
        int level
        int sequence
        int start_offset
        int end_offset
    }
    structure_analyses {
        uuid id PK
        uuid document_id FK
        varchar structure_status
        varchar passage_status
        jsonb passage_config
    }
    paragraphs {
        uuid id PK
        uuid book_id FK
        uuid document_id FK
        uuid structural_node_id FK
        int sequence
        int document_sequence
        varchar kind
        text text
    }
    passages {
        uuid id PK
        uuid book_id FK
        uuid document_id FK
        uuid structural_node_id FK
        int sequence
        int document_sequence
        int token_count
        text text
    }
    passage_paragraphs {
        uuid passage_id PK
        int position PK
        uuid paragraph_id FK
        boolean is_overlap
        int text_start
        int text_end
    }
    extraction_runs {
        uuid id PK
        uuid book_id FK
        uuid document_id FK
        uuid structural_node_id FK
        varchar status
        varchar scope_type
        varchar model_configuration_id
        jsonb model_snapshot
        jsonb parameters
        int total_passages
        int units_extracted
    }
    extraction_executions {
        uuid id PK
        uuid extraction_run_id FK
        uuid passage_id FK
        varchar knowledge_type
        varchar status
        boolean needs_review
        jsonb model_configuration
        varchar prompt_name
        varchar prompt_version
        text raw_response
    }
    extraction_attempts {
        uuid id PK
        uuid execution_id FK
        uuid extraction_run_id FK
        uuid passage_id FK
        int attempt_number
        varchar kind
        varchar status
        varchar validation_outcome
        jsonb model_configuration
        text raw_response
    }
    extraction_passage_records {
        uuid id PK
        uuid extraction_run_id FK
        uuid passage_id FK
        int document_sequence
        varchar status
    }
    knowledge_units {
        uuid id PK
        uuid book_id FK
        uuid document_id FK
        uuid extraction_run_id FK
        uuid extraction_execution_id FK
        uuid chapter_node_id FK
        uuid section_node_id FK
        uuid equation_id FK
        varchar knowledge_type
        varchar title
        text content
        jsonb details
        int schema_version
        varchar content_fingerprint
        varchar origin
        varchar source_status
        jsonb source_snapshot
        varchar validation_status
        varchar review_status
        jsonb metadata
    }
    knowledge_unit_passages {
        uuid knowledge_unit_id PK
        uuid passage_id PK
        int position
        varchar role
        text quote
        int quote_start
        int quote_end
        uuid structural_node_id FK
        varchar verification_status
        timestamptz verified_at
    }
    knowledge_relationships {
        uuid id PK
        uuid book_id
        uuid source_unit_id FK
        uuid target_unit_id FK
        varchar relationship_type
        varchar origin
        varchar review_status
        text evidence_quote
        uuid extraction_run_id FK
        uuid extraction_execution_id FK
    }
    knowledge_relationship_passages {
        uuid relationship_id PK
        uuid passage_id PK
        int position
    }
    review_flags {
        uuid id PK
        uuid book_id FK
        uuid knowledge_unit_id FK
        uuid extraction_attempt_id FK
        uuid relationship_id FK
        uuid extraction_run_id FK
        varchar code
        varchar severity
        varchar dedupe_key
        varchar raised_by
        varchar status
        timestamptz resolved_at
        text resolution_note
    }
    equation_sources {
        uuid knowledge_unit_id PK
        uuid equation_id FK
        uuid passage_id FK
        uuid structural_node_id FK
        text original_text
        text source_latex
        varchar capture_status
    }
    equation_reconstructions {
        uuid id PK
        uuid knowledge_unit_id FK
        text reconstructed_latex
        varchar math_validation_status
        varchar review_status
    }
```

---

## 3. Migration chain (single linear head: `6a1c3d9e7f20`)

| # | revision | down_revision | file | what it does | downgrade |
|---|---|---|---|---|---|
| 1 | 5fb1e78179cf | None | 20261107_..._create_books_documents_and_processing_.py | `CREATE EXTENSION IF NOT EXISTS vector` (line 24); books, documents, processing_runs, processing_errors | drops the 4 tables, keeps the extension |
| 2 | 25205d1bf12c | 5fb1e78179cf | 20261108_..._add_extracted_blocks_... | extracted_blocks; processing_runs stage/progress/result_summary + stage CHECK | drops them |
| 3 | c0bd96cbff22 | 25205d1bf12c | 20261108_..._add_equations_... | equations; equation_status/summary; widens block_type CHECK | **lossy**: `UPDATE extracted_blocks SET block_type='other' WHERE block_type='equation'` (line 83), drops equations |
| 4 | 4b5cbd1ad745 | c0bd96cbff22 | 20261112_..._add_structural_nodes_... | structural_nodes, structure_analyses, paragraphs, passages, passage_paragraphs | drops them |
| 5 | e33c9630cffb | 4b5cbd1ad745 | 20261113_..._pipeline_stages_retry_... | books.publisher/year; processing_errors.stage/retry_attempt (backfilled from details JSON, line 42); processing_runs retry_count/text_completed_at/stage_results/updated_at; stage widened to varchar(30) + 12-value CHECK; backfill text_completed_at (line 50) | **lossy**: stages mapped to 'normalizing' (line 60), columns dropped |
| 6 | 3ff86bf68465 | e33c9630cffb | 20261116_..._add_knowledge_units_... | extraction_runs, knowledge_units, knowledge_relationships, knowledge_unit_passages, knowledge_relationship_passages | drops all knowledge |
| 7 | 454b5af3fce9 | 3ff86bf68465 | 20261117_..._add_extraction_executions_and_attempts | extraction_executions, extraction_attempts, knowledge_units.extraction_execution_id | drops them |
| 8 | b9221d0781db | 454b5af3fce9 | 20261117_..._extraction_run_progress_... | run scope/model snapshot/counters, executions.context, knowledge_units.content_fingerprint; status CHECK gains 'needs_review' | **lossy**: needs_review → completed (line 66) |
| 9 | 1eb6b9dd22a0 | b9221d0781db | 20261118_..._day_4_provenance_... | extraction_passage_records, equation_reconstructions, equation_sources, review_flags; many columns on attempts/relationships/unit_passages/units; CHECK changes; four data backfills (lines 241-281) | **destructive**: deletes relationships of the 3 new types and 'relationship' executions (lines 287-288), drops flags / equation sources / passage records |
| 10 | 6a1c3d9e7f20 | 1eb6b9dd22a0 | 20261125_..._review_flag_source_outside_target | hand-written: adds code 'source_outside_target' to the flag CHECK | deletes flags with that code (line 41) |

Observations
- Linear, one head, no branches/merges. Every migration has a real `downgrade()`.
- No upgrade deletes or rewrites user data; upgrades only add and backfill. All lossy steps are in downgrades and are documented in the docstrings.
- All migrations run in one transaction (`env.py:41-45`, no `transaction_per_migration`), so a failed multi-step upgrade rolls back completely (PostgreSQL transactional DDL).
- `env.py:42` does not set `compare_server_default=True`; Alembic autogenerate also never compares CHECK constraints (the migrations say so: 25205 line 47, b922 line 43, 1eb6 line 177, 6a1c line 33). So `tests/test_migrations.py:46-52` (`compare_metadata == []`) cannot detect CHECK-constraint or server-default drift.
- Manual model-vs-migration comparison (all tables, columns, types, nullability, server defaults, FKs + ON DELETE, unique constraints, indexes, CHECK value lists): **no drift found**. (One CHECK line in 1eb6, the review_flags code list at file line 120, was read truncated; it is superseded by 6a1c which matches the model.)
- pgvector: installed three times (docker image `pgvector/pgvector:pg16`, `database/init/01-pgvector.sql:1`, migration 1 line 24) and listed in `requirements.txt:10`. **No column, model or query uses it.** The migration comment says "Embeddings are not implemented yet". Side effect: migration 1 fails on any PostgreSQL without the extension available or without the privilege to create it.

---

## 4. Repository inventory

| file | class | methods | commits? |
|---|---|---|---|
| app/repositories/book_repository.py | BookRepository | add (flush), get, find_by_identity, list_all | no (flush only) |
| document_repository.py | DocumentRepository | add (flush), get, get_by_hash | no |
| processing_repository.py | ProcessingRepository | lock_document (FOR UPDATE), add_run (flush), get_run, latest_run, latest_active_run, count_runs, update_progress, set_retry_count, clear_progress, add_error, list_errors | no |
| processing_repository.py | ExtractedBlockRepository | replace_for_document (delete + batched insert), count, list, ids_by_sequence | no ("caller commits") |
| processing_repository.py | EquationRepository | crop_references, replace_for_document, count, list | no |
| structure_repository.py | StructureRepository | latest_text_run, blocks, equation_ids_by_block, replace_structure, replace_passages, get_analysis, update_analysis (flush), nodes, paragraphs, count_paragraphs, passages, count_passages, passage, passage_position, adjacent_passage, paragraphs_by_ids, passage_paragraph_ids, paragraph_counts_by_node, passage_counts_by_node | no |
| passage_repository.py | PassageRepository | book_scope, chapter_scope, section_scope, scope_from_ids, select, count, subtree_ids, neighbours, get_book, source_of, outline | no (read only) |
| extraction_repository.py | ExtractionRepository | create_run, get_run, list_runs, refresh_status, mark_started, update_progress, finish, cancel, has_active_run, finished_pairs, run_pairs, store_execution, find_duplicate, find_possible_duplicate, same_title_elsewhere, run_executions, failed_passage_count, knowledge, count_knowledge, create_passage_records, passage_records, passage_record, passage_status_counts, errored_passage_count, start_passage, finish_passage, relationships_done, store_relationship_execution, store_source_units, unit_equation_ids | **YES — 11 commits** (lines 180, 206, 211, 219, 228, 343, 501, 547, 585, 620, 648) |
| knowledge_repository.py | KnowledgeRepository | list, count, counts_by, relationship_counts, attempt_outcomes, failed_executions, get, execution_of, passages, node_titles, sources_of, set_review | **YES — 1 commit** (line 135) |
| relationship_repository.py | RelationshipRepository | get, find_edge, units, for_unit, list | no |
| review_flag_repository.py | ReviewFlagRepository | find_open, get, list, open_for_unit, counts_by_code | no |

Commit counts in services (grep `.commit()`): pipeline_service 7, document_processing_service 10, structure_service 3, document_service 2, relationship_service 3, provenance_service 2, review_flag_service 3, evaluation/runner 2.

Session lifecycle
- `database/connection.py:30-31`: `get_session()` builds a new `sessionmaker` per call with `autoflush=False, expire_on_commit=False`.
- `session_scope()` (`connection.py:34-44`) never commits; it rolls back on exception and closes. "Callers commit explicitly."
- Sessions are created by the Streamlit UI (one `session_scope()` per interaction, ~35 call sites in `app/ui/*.py`), by the two background job runners (`app/services/job_runner.py`, `extraction_job_runner.py`: one session per job, ThreadPoolExecutor), and by CLI tools.
- Convention is inconsistent: Phase 1 repositories never commit (services do); Phase 2 `ExtractionRepository` and `KnowledgeRepository` commit themselves; `ReviewFlagService` / `RelationshipService` take `commit: bool = True`.
- Row locking exists only for documents: `processing_repository.py:26-28` and `structure_service.py:275`.

---

## 5. How the model represents things

- Book vs document: `books` is the logical work (identity = lower(title)+lower(author)); `documents` is an uploaded file (identity = sha256, globally unique). 1:N. All derived data hangs off the document; several tables also carry a denormalised `book_id`.
- Blocks: `extracted_blocks`, ordered by `sequence_number`, replaced wholesale on reprocess.
- Structural nodes: adjacency list (`parent_id`, `level`, `sequence`), per document, replaced wholesale.
- Paragraphs: per node + per document order; offsets into the canonical text.
- Passages: derived from paragraphs via `passage_paragraphs` (ordered, with optional char range and overlap flag); regenerable.
- Knowledge units: single table for all 7 types; typed content in `details` JSONB (`schema_version`), with `title/content/summary` projections.
- Evidence: `knowledge_unit_passages` (role, quote, quote_start/quote_end char offsets within the passage, page copy, verification status/issues/time) plus `knowledge_units.source_snapshot` JSONB (passage_id, document_id, pages, excerpt) to survive passage regeneration.
- Relationships: `knowledge_relationships` (typed, directed, same-book guaranteed by composite FK) + `knowledge_relationship_passages`.
- Equations: Phase 1 `equations` (per document); a unit of type 'equation' may point at one (`knowledge_units.equation_id`, SET NULL) and has a 1:1 `equation_sources` row with the source text/LaTeX/image reference copied in; `equation_reconstructions` exists but nothing writes to it.
- Runs: `extraction_runs` (scope, counters, `model_snapshot`, `parameters`) → `extraction_executions` (passage x category, `model_configuration` snapshot, prompt name/version, generation parameters, usage, raw_response) → `extraction_attempts` (per model call, own snapshot). `extraction_passage_records` tracks per-passage state for resume.
- Review flags: see section 7.
- Human review: `knowledge_units.review_status` and `knowledge_relationships.review_status` only.

---

## 6. integrity_service (app/services/integrity_service.py)

Report only. `IntegrityValidator.validate()` returns `list[ValidationIssue]`; there is no write, delete or repair anywhere in the file.

Checks (all scoped to one document, Phase 1 data only):
- document exists; book exists; run belongs to the document; original file exists in storage (if a storage backend was passed).
- extracted text exists; extraction summary recorded; block page numbers within `page_count`; info on empty pages; warning on failed OCR pages / partial status.
- nodes exist; node.book_id matches; parent in same document; level = parent.level + 1; parent precedes child; roots have level 0; node sequence is 0..n-1; duplicate sibling nodes (warning); page range inverted / beyond last page.
- paragraphs: book matches, node in same document, non-empty text.
- passages: exist; book matches; node in same document; non-empty; token_count > 0; page ranges; per-node sequence 0..n-1; document_sequence 0..n-1; every passage linked to a paragraph; links do not cross sections; nodes with text have passages.
- structure_analyses row exists with both statuses 'completed' and no error-severity issues recorded.

Not checked:
- Anything in Phase 2: knowledge units, source links, relationships, flags, runs, executions, passage records, equation sources.
- Equations at all (sequence, block link, crop file existence).
- Block sequence continuity; paragraph sequence / document_sequence continuity; offsets (start < end, monotonic, within text length); paragraph page ranges; passage text actually equal to the concatenation of its paragraphs; paragraph↔document consistency of `passage_paragraphs` beyond node equality.
- All page-range checks are skipped when `page_count` is missing/0 (`integrity_service.py:109, 198`).
- `linked = select(PassageParagraph.passage_id).distinct()` (line 260) is not restricted to the document, so `NOT IN` scans the whole link table for every validation.

---

## 7. Human review data

- `review_flags` are machine findings, not decisions. Docstring `knowledge.py:597-601`: "Flags are findings, not decisions: this is not a review workflow." `raised_by` allows 'system' | 'model' | 'human', but the only call sites that set it pass 'system' (default) or 'model' (`relationship_service.py:153`); no code path found that raises a flag with 'human'.
- Flag states: open → resolved | dismissed, with `resolved_at` and free-text `resolution_note` (`review_flag_service.py:138-149`). `resolve_missing` auto-resolves system flags that no longer apply (lines 151-163). There is no `resolved_by`; a human dismissal and a system auto-resolution are distinguishable only by the note text. A closed flag is never reopened; a new open one can be created (partial unique index covers only status='open').
- `knowledge_units.review_status` ('unreviewed','approved','rejected','needs_changes') is the human decision. It is set by `KnowledgeService.review` → `KnowledgeRepository.set_review` (`knowledge_repository.py:127-135`), which also writes `metadata["review"] = {status, note, at}` into the unit's JSONB metadata and commits.
  - Who: not recorded. There is no user/reviewer concept anywhere in `app/` or `database/` (grep for reviewer|reviewed_by|user_id|edited_by: no schema hits).
  - When: only the latest decision's ISO timestamp, inside JSONB (not a column, not indexed, not typed).
  - History: none. Each decision overwrites the previous `metadata["review"]`; setting 'unreviewed' with no note removes it (line 133).
- `knowledge_relationships.review_status`: set by `relationship_service.py:186-195`; no note, no timestamp, no identity, and the table has no `updated_at`.
- Editing: there is no code path that edits a knowledge unit's title/content/details after it is stored (grep for assignments: only `review_status`, and `provenance_service.py:223` which downgrades `validation_status` 'valid' → 'uncertain'). So "original vs corrected" preservation does not exist because correction does not exist. `origin='human'` is declared (`knowledge.py:39`) but nothing creates such units.
- The raw LLM output is preserved separately in `extraction_attempts.raw_response` / `extraction_executions.raw_response` ("truncated by the service", `knowledge.py:209`), linked via `knowledge_units.extraction_execution_id` (SET NULL if the run is deleted).

---

## 8. Cascade behaviour in practice

Delete a document (`document_service.py:135-178`, DB cascades):
- removed: processing_runs, processing_errors, extracted_blocks, equations, structural_nodes, paragraphs, passages, passage_paragraphs, structure_analyses, extraction_runs scoped to the document (+ their executions, attempts, passage records), **knowledge_units of the document** (+ source links, relationships touching them, review flags, equation_sources, equation_reconstructions) — including every human review decision.
- If it was the last document, the book is deleted too (line 165-169), taking book-scoped runs with it.
- The docstring (lines 136-137) lists "blocks, equations, structure, passages" and does not mention knowledge. Tests assert the behaviour (`test_knowledge_models.py:444`, `test_day5_integrity.py:86`).
- Only `processing_status` pending/processing blocks deletion (lines 147-153); an active extraction run does not.

Re-detect structure (`structure_repository.py:70-72` deletes all nodes of the document):
- cascades to paragraphs, passages, passage_paragraphs, **knowledge_unit_passages**, **knowledge_relationship_passages**.
- sets NULL: knowledge_units.chapter_node_id/section_node_id, extraction_runs.structural_node_id, knowledge_unit_passages.structural_node_id (moot, row is gone), equation_sources.structural_node_id/passage_id, extraction_executions/attempts/passage_records.passage_id.
- knowledge units survive, with `source_snapshot` as the only remaining provenance.

Regenerate passages (`structure_repository.py:121`): same as above minus nodes/paragraphs.

Re-extract equations (`processing_repository.py:177`): knowledge_units.equation_id and equation_sources.equation_id become NULL.

Delete an extraction run: executions, attempts, passage records go; units and relationships stay (run/execution ids NULL).

---

## 9. Findings

Priority: P0 data loss/corruption in normal use now; P1 serious, likely to bite; P2 should fix; P3 minor/enhancement.

### Defects

D-01 P1 CONFIRMED — Regenerating structure or passages silently strips all evidence links from existing knowledge and defeats dedupe/resume.
`database/models/knowledge.py:416-418` (knowledge_unit_passages.passage_id ON DELETE CASCADE), `app/repositories/structure_repository.py:70-72, 121`, `app/knowledge/fingerprint.py:50-55` (fingerprint includes the primary passage id), `app/repositories/extraction_repository.py:248-261` (finished_pairs keyed on passage_id), `:348-381` (near-duplicate check joins on the link row).
After a reprocess, units keep only a JSON snapshot; quote offsets, verification status and the primary-source row are gone. Because new passages get new ids, a later extraction sees nothing as "finished" and nothing as duplicate, so the whole book is re-extracted (cost) and every unit is stored a second time next to its orphaned, possibly human-approved twin. No guard was found in `document_processing_service.py`, `structure_service.py`, `pipeline_service.py` or `document_service.py` (grep for knowledge/ExtractionRun: no hits).

D-02 P1 CONFIRMED — Human review has no identity, no history, and lives in an untyped JSON blob.
`app/repositories/knowledge_repository.py:127-135`, `database/models/knowledge.py:356-360`, `app/services/relationship_service.py:186-195`, `knowledge.py:487`.
An approval cannot be attributed, earlier decisions are overwritten, the timestamp is a string inside `metadata`, and relationship reviews have no timestamp or note at all.

D-03 P1 CONFIRMED — Deleting a document destroys all knowledge and review decisions derived from it, with a docstring that does not say so and no export/soft delete.
`database/models/knowledge.py:308-310`, `app/services/document_service.py:135-178`.

D-04 P2 CONFIRMED — A cancelled run can be overwritten as completed/failed/needs_review.
`app/repositories/extraction_repository.py:213-219` (`finish` sets status unconditionally) vs `:221-229` (`cancel`); callers `app/services/knowledge_extraction_service.py:557, 569, 585-592` only re-read status before each extraction (532-548), not before finishing.

D-05 P2 CONFIRMED — "One active extraction run per book" is check-then-insert with no lock and no constraint.
`app/services/knowledge_extraction_service.py:361-367`, `app/repositories/extraction_repository.py:231-244`. Two Streamlit sessions can both start runs and double-spend on the LLM. There is no partial unique index on extraction_runs (book_id) WHERE status IN ('pending','processing').

D-06 P2 CONFIRMED — Creating a run is two commits; a failure between them leaves a 'pending' run with no passage records.
`app/repositories/extraction_repository.py:175-181` (commit) and `:493-501` (commit), called from `knowledge_extraction_service.py:367-391`. The stray run blocks new runs for the book until it goes stale.

D-07 P2 CONFIRMED — Dedupe is application-only; `(book_id, content_fingerprint)` is a plain index.
`database/models/knowledge.py:320, 385`; `extraction_repository.py:355-362`. Concurrent or retried stores can insert identical units.

D-08 P2 CONFIRMED — A unit's review status is not invalidated when the system later changes the unit.
`app/services/provenance_service.py:220-223` flips `source_status` to 'invalid' and `validation_status` 'valid' → 'uncertain' without touching `review_status`; an 'approved' unit stays approved. `set_review` (knowledge_repository.py:127-135) likewise allows approving a unit with open error flags or invalid sources.

D-09 P2 CONFIRMED — Denormalised `book_id` columns are not tied to the parent's book.
`database/models/structure.py:50-51, 105-106, 148-149`; `knowledge.py:84-87, 307-310, 605`. Only knowledge_relationships uses a composite FK. `knowledge_unit_passages` (knowledge.py:412-418) has nothing preventing a link to a passage of another book or document. integrity_service checks this for nodes/paragraphs/passages only; provenance_service checks units at verification time (provenance_service.py:190, 262), i.e. after the fact.

D-10 P2 CONFIRMED — Mixed commit ownership and `commit=True` defaults.
`app/repositories/extraction_repository.py` (11 commits) and `knowledge_repository.py:135` commit inside repositories while Phase 1 repositories never do; `app/services/review_flag_service.py:99, 122-123, 138, 147-148` and `relationship_service.py:96-97, 140-141, 193-194` default to committing the caller's transaction. Any helper called inside `store_execution`'s `after_store` without `commit=False` would commit a half-stored execution.

D-11 P2 CONFIRMED — Run counters are incrementally maintained copies that can drift.
`app/repositories/extraction_repository.py:328-342, 608-619, 646-647` (`+=` on a long-lived ORM object, no row lock); nothing recomputes them, and they are not adjusted when units are deleted.

D-12 P2 CONFIRMED — Lost update on `knowledge_units.metadata`.
`knowledge_repository.py:129-134` reads the whole dict, changes one key and writes it back; `extraction_repository.py:314` writes `same_title_as` into the same column. No row lock or version column.

D-13 P3 CONFIRMED — Flag creation race aborts the surrounding transaction.
`app/services/review_flag_service.py:103-123`: find_open then insert; a concurrent insert violates the partial unique index and the IntegrityError is not caught (unlike `book_service.py:29-38`, which uses a savepoint).

D-14 P3 CONFIRMED — Symmetric relationships are deduplicated only in code.
`relationship_service.py:118-122` vs `knowledge.py:522-524` (unique is direction-sensitive).

D-15 P3 CONFIRMED — Two SET NULL foreign keys to structural_nodes have no index.
`knowledge.py:89-91` (extraction_runs.structural_node_id), `knowledge.py:673-675` (equation_sources.structural_node_id). Every node delete during structure regeneration scans both tables.

D-16 P3 CONFIRMED — `integrity_service.py:260-265`: `NOT IN (SELECT DISTINCT passage_id FROM passage_paragraphs)` is not scoped to the document.

D-17 P3 CONFIRMED — N+1 in `KnowledgeService.items` (`knowledge_service.py:173-175`, one `session.get` per id). INFERRED: `unit_from_record` reads `record.sources` (`app/knowledge/records.py:76-77`), so any list of units converted with it lazy-loads sources per unit.

D-18 P3 CONFIRMED — Unbounded reads: `book_repository.py:30-36`, `library_service.py:66-72` (all books and documents, no paging); `extraction_repository.py:434-441` (all executions of a run including raw_response text), `:503-510`; `passage_repository.py:82-94` with `limit=None` (all passage texts of a book); `relationship_repository.py:41-63` and `review_flag_repository.py:43-71` with `limit=None`; `extraction_repository.py:254-260` puts every passage id of the scope into one IN list.

D-19 P3 CONFIRMED — Free-text columns that the code treats as enumerations have no CHECK: `structure.py:55` (node_type, deliberate), `structure.py:113-114` (paragraphs.kind), `document.py:45` (file_format), `processing.py:156` (processing_errors.stage). Offsets have no ordering CHECK (`structure.py:67-68, 119-120, 161-162`).

D-20 P3 CONFIRMED — Money stored as float: `knowledge.py:123, 199, 274` (estimated_cost_usd), summed in Python (`extraction_repository.py:341-342`).

D-21 P3 CONFIRMED — Redundant/legacy columns: `extraction_attempts.outcome` kept beside status + validation_outcome (`knowledge.py:253-258`); `extraction_runs.model_name/prompt_version` beside model_snapshot/parameters (`knowledge.py:97-98`); last raw response stored on both execution and attempt (`knowledge.py:210, 276`); `equation_reconstructions` table unused (`knowledge.py:696-701`).

D-22 P3 CONFIRMED — pgvector is a hard dependency of migration 1 but unused: `database/migrations/versions/20261107_5fb1e78179cf_...py:23-24`, `database/init/01-pgvector.sql:1`, `requirements.txt:10`.

D-23 P3 CONFIRMED — Drift detection is blind to CHECK constraints and server defaults: `database/migrations/env.py:42`, `tests/test_migrations.py:46-52`.

D-24 P3 CONFIRMED — `docker-compose.yml:9-10` publishes PostgreSQL on all host interfaces.

D-25 P3 CONFIRMED — `documents.sha256_hash` is globally unique (`document.py:48`), so the same file cannot be attached to a second book. Possibly intended; noted because it is a product limit.

D-26 P3 INFERRED — Document deletion is not blocked by an active extraction run (`document_service.py:147-153` checks processing_status only); the worker would hit FK errors or missing rows mid-run.

D-27 P3 INFERRED — JSON-embedded ids can dangle: `knowledge_units.source_snapshot[].passage_id`, `metadata.same_title_as`, `review_flags.details.passage_id`, `extraction_executions.context_passages_dropped`. By design for the snapshot; `knowledge_service.py:247` parses `same_title_as` without checking existence.

### Optional enhancements (not defects)
- Partial unique index for one active processing run per document (today enforced correctly with FOR UPDATE).
- `review_events` table (unit/relationship id, actor, decision, note, at) instead of metadata JSON; `resolved_by` on review_flags.
- Stable passage identity (content hash or (document, node path, sequence)) so links survive regeneration, or ON DELETE SET NULL + keep the link row.
- DB trigger for `updated_at`.
- Keyset pagination for library and flag/relationship lists.

### Done well — do not change
- Naming convention on MetaData (`base.py:7-13`) and explicit constraint names: makes migrations deterministic.
- Every FK declares ON DELETE; relationships use `passive_deletes=True`; a test asserts the documented delete rule for every Phase 2 FK (`tests/test_day5_integrity.py:70-84`).
- Composite FK (unit_id, book_id) guaranteeing both ends of a relationship share a book (`knowledge.py:512-521`).
- `review_flags` uses three real nullable FKs + `num_nonnulls(...) = 1` instead of a polymorphic (type, id) pair; partial unique indexes make flag raising idempotent.
- Partial unique index for one primary source per unit (`knowledge.py:442-447`).
- Rich CHECK constraints (ranges, ordering, not-blank, jsonb_typeof, "failed implies needs_review").
- Model configuration snapshots on run, execution and attempt, with prompt name/version and generation parameters; raw responses kept.
- `source_snapshot` + `equation_sources` keep original source material apart from model output.
- Replace-all-in-one-transaction pattern for blocks/equations/structure/passages (`processing_repository.py:121-130, 171-182`, `structure_repository.py:59-158`), with `SELECT ... FOR UPDATE` on the document.
- `book_service.py:29-38`: savepoint + re-read for the concurrent-insert race.
- Migrations: linear, all reversible, data backfills in upgrades, lossy steps documented; `tools/check_migrations_on_copy.py` works on a copy only.
- LIKE-pattern escaping in search (`knowledge_repository.py:55`).
- timestamptz everywhere with the session time zone forced to UTC (`connection.py:21`).
- alembic.ini holds no database URL; it comes from settings.

---

## 10. Tests

Test database isolation (`tests/conftest.py`)
- URL: `TEST_DATABASE_URL` if set, otherwise the application `DATABASE_URL` (read through `get_settings()`, i.e. from `.env`) with the database name suffixed `_test` (lines 35-46). Same server, same role and password as the developer database.
- Guard: `if "_test" not in (url.database or ""): raise RuntimeError(...)` (lines 41-45). It is a substring test.
- `ensure_database` connects to the `postgres` maintenance database on that server and runs `CREATE DATABASE "<name>"` if missing (lines 49-66). Needs CREATEDB.
- Schema is built once per session with `alembic upgrade head` (lines 75-76, 92-97), which also runs `CREATE EXTENSION IF NOT EXISTS vector` in the test database.
- After every test: `TRUNCATE {TABLES} CASCADE` (lines 107-114). The TABLES list (27-32) omits review_flags, equation_sources, equation_reconstructions and extraction_passage_records; they are emptied only because of CASCADE.
- An autouse fixture replaces `database.connection.get_engine` with a function that raises (lines 79-89). No module imports `get_engine` by name, so the guard is effective for code that goes through `session_scope`/`get_session`.
- Migration tests use two more databases, `<db>_test_migrations` (`tests/test_migrations.py:26-34`) and `<db>_test_migrations_day4` (`tests/test_day4_migration.py:21-29`), and run `alembic downgrade base` in them (drops every table there).
- Nothing drops a database or a schema; the three test databases stay on the developer's server.
- Conclusion: with default settings the suite cannot touch application data; it does connect to the developer's real PostgreSQL server and creates three databases there. The remaining risk is a `TEST_DATABASE_URL` that points at a real database whose name happens to contain `_test`.
- Not parallel-safe: one shared database and TRUNCATE per test (no pytest-xdist in requirements.txt).

What is asserted (from test names and fixtures)
- test_models.py (24), test_day4_models.py (12), test_day5_models.py (8), test_knowledge_models.py (33): constraints, defaults, uniqueness, cascades, vocabularies matching code enums.
- test_migrations.py (6): upgrade creates schema + extension, `compare_metadata == []`, downgrade/upgrade repeatable, knowledge migration preserves Phase 1 rows.
- test_day4_migration.py (3): backfill and downgrade of the Day 4 migration on seeded data.
- test_integrity.py (20), test_day5_integrity.py (4): each validator check; FK delete rules.
- test_delete_document.py (6): delete paths and file cleanup.

Gaps
- No test for D-01 (reprocess then re-extract), D-04 (cancel vs finish), D-05/D-06 (concurrent or half-created runs), D-07.
- No concurrency tests for the extraction layer (only upload and processing tests use threads).
- No assertion that CHECK constraints / server defaults match the models after migration (only hand-written vocabulary tests).
- Review tests cover "saved with a note and can be undone" only; nothing about history or attribution (there is none to test).
- Downgrade is tested from head to base on an empty database and for two specific revisions with data; not per revision.
- No test runs the migrations as a non-superuser role or on a server without pgvector.
- `tools/check_migrations_on_copy.py`: only `fingerprint()` is tested (`tests/test_day5_tools.py:33-39`), not the copy/downgrade/upgrade flow.
