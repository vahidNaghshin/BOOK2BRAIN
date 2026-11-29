# Phase 3 — Knowledge engineering: plan

Date: 2026-11-29 · Status: **steps 1–4 and 6–8 implemented** (see §10); step 5 waits for books

Phase 3 turns per-passage knowledge units into a connected library. It covers normalising terms, grouping duplicates, linking ideas across passages and books, flagging contradictions, and semantic retrieval.

## 1. Starting point (measured on the development database, 2026-11-29)

| Fact | Value | Consequence for Phase 3 |
|---|---|---|
| Books / documents / passages | 2 / 2 / 210 | Enough to build on; too little overlap to test cross-book synthesis (see §6) |
| Knowledge units | 589 (concept 161, principle 129, example 98, evidence 75, equation 52, method 44, framework 30) | — |
| Reviewed units | 0 | Phase 3 output can only be *suggestions*; nothing can be treated as confirmed yet |
| Source status | 567 `verified`, 22 `invalid` | "verified" is not yet trustworthy (audit R-09) |
| Units whose title repeats another unit's (case-insensitive) | 135 of 589 (23%); e.g. "H-JEPA" ×15, "Regularized methods" ×7 | Within-book canonicalisation has immediate value and needs no embeddings |
| Exact title overlap **between** the two books | 0 | Cross-book matching needs semantic similarity, and books that share a topic |
| Relationships | 6 (4 `related_to`), all within one book | Relationship extraction per passage finds almost nothing; it needs chapter- and library-level candidates |
| Noise concepts | bare acronyms such as "AI", "DL", "NN", "NLP" | Normalisation must link acronyms to their long forms and flag stand-alone acronyms |
| `pgvector` | Extension installed, no vector column yet | First real use is here |

## 2. Relation to the audit roadmap

Phase 3 writes **new** tables that reference `knowledge_units`. It does not change extraction, so it does not depend on the audit work, but three audit items affect how trustworthy its output is:

| Audit item | Effect on Phase 3 | Recommendation |
|---|---|---|
| R-03 type-aware dedup (step 2) | Fewer silently dropped units to group | Do it independently; it is small |
| R-09 truthful `verified` | Canonical groups and contradictions cite evidence; "verified" must mean something | Show source status on every suggestion; do not filter on `verified` until R-09 lands |
| R-10 stable passages | Re-extraction after regeneration duplicates units; Phase 3 would then re-group them | Canonical membership is recomputed by an idempotent job, so it tolerates this; R-10 is still needed |
| R-11 review | Merges and cross-book links need human confirmation | Phase 3 has its own minimal confirm/reject on suggestions; it moves onto R-11 events when R-11 exists |
| R-12 evaluation | No quality figure for Phase 3 is quoted until it has a human-labelled set | Built into §5 |

## 3. Design principles

1. **Never merge or delete units.** Grouping is a separate layer: a canonical entry plus member links. Every unit keeps its book, passage and quote.
2. **Suggestions until confirmed.** Everything produced by similarity or a model has origin `ai_suggested` and decision `suggested`. Only a person sets `confirmed` or `rejected`.
3. **Disagreement is data.** A contradiction is an edge between two attributed units, not a resolved answer.
4. **Deterministic first, embeddings second, LLM last.** Each stage only gets the pairs the cheaper stage could not settle.
5. **Idempotent, resumable jobs** keyed by unit content fingerprint and model id, like Phase 2 runs.
6. **No new infrastructure.** PostgreSQL + pgvector + NetworkX in memory for analysis. No Neo4j or LangGraph.

## 4. Work items

### 3.0 Land the graph viewer (already written, uncommitted)

`app/services/knowledge_graph_service.py`, `app/ui/graph.py`, `app/ui/theme.py`, `tests/test_knowledge_graph.py`. Commit them first; they become the place where canonical groups and cross-book links are shown.

### 3.1 Term normalisation (no model)

- `app/knowledge/normalise.py`: a canonical key per title, built from Unicode, case, hyphen, whitespace and simple plural rules; parenthetical acronyms (`"Energy-based models (EBMs)"` → long form + alias `EBM`); a stand-alone acronym resolves to a long form seen in the same book.
- Flag (do not delete) stand-alone acronym units that have no long form: new review-flag code `acronym_only`.
- Pure functions, table-driven tests from real titles in the database.

### 3.2 Canonical entries within a book

Schema (one reversible migration, checked with `tools/check_migrations_on_copy`):

- `canonical_entries`: id, label, canonical_key, knowledge_type, scope (`book` | `library`), book_id (nullable for library scope), description, created/updated.
- `canonical_members`: canonical_entry_id, unit_id, match_method (`exact_key` | `alias` | `embedding` | `llm` | `manual`), score, decision (`suggested` | `confirmed` | `rejected`), decided_by, decided_at. Unique (entry, unit).

Job: group units by (book, type, canonical key). Same key and same type → one entry. Same key across types (concept vs principle, a finding in Phase 2) → linked entries, not one. Expected first result: about 135 units fall into groups.

UI: a "Canonical" tab on the Knowledge screen listing groups and their members with source quotes, plus confirm/reject per member.

### 3.3 Embeddings

- `knowledge_unit_embeddings`: unit_id, model_id, dimension, content_hash, vector. Unique (unit_id, model_id). HNSW index per model.
- Embedded text: `type: title — content` (plus summary when present). The quote is not embedded.
- Provider interface beside the extraction providers: **Amazon Bedrock Titan Text Embeddings v2** as default (Bedrock is already configured), Ollama `nomic-embed-text` as the local option. Model id is stored with every vector; changing the model creates new rows instead of overwriting.
- Batch job: embeds only units whose content hash has no vector for the chosen model; records token usage.

### 3.4 Semantic retrieval

- `KnowledgeSearchService.search(query, filters)`: vector top-k with filters (book, type, review status, source status), expanded through canonical entries so one hit brings its siblings. Each result carries book, chapter, pages and quote.
- A search box on the Knowledge screen.
- Retrieval evaluation: 20–30 questions **written by a person**, each with the units that should be found; report recall@10 and MRR per question set. This is the first Phase 3 metric.

### 3.5 Cross-book canonical suggestions

- Candidates: embedding neighbours across books with the same or compatible type above a threshold, plus alias matches.
- An LLM pair check (typed output: `same` | `broader` | `narrower` | `related` | `different`, with a one-line reason) only for candidates in an uncertain similarity band. Prompt versioned like Phase 2 prompts.
- `same` → suggested member of a `library` scope entry; `broader`/`narrower` → suggested hierarchy edge (3.6).

### 3.6 Library-level relationships and contradictions

- `knowledge_relationships` enforces same-book endpoints with a composite foreign key, and that rule is kept. Cross-book edges go into a new `library_relationships` table (source_unit_id, target_unit_id, type, origin, decision, reason, model snapshot). Types: `similar_to`, `broader_than`, `complements`, `contradicts`, `supports`.
- Contradiction candidates: principle/evidence/concept pairs that are highly similar in topic (embedding) from different books or chapters. The LLM judge answers `agrees` | `contradicts` | `complements` | `unrelated` and must quote both sources. Stored as suggestions only.
- Within a book: chapter-level relationship extraction, as the Phase 2 report recommends (limitation 6). Candidate pairs come from embeddings instead of a single passage, and the allowed type matrix from `app/knowledge/relationships.py` goes into the prompt.

### 3.7 Library graph

Extend `KnowledgeGraphService` with a library view: canonical entries as nodes, books as groups, library relationships as edges, filterable by decision. NetworkX for simple analysis (most connected concepts, concepts unique to one book, isolated units).

## 5. Acceptance criteria

| Capability | Criterion | How measured |
|---|---|---|
| Normalisation | Every title in the current database gets a key; acronym cases in tests pass | Unit tests on real titles |
| Within-book grouping | No unit modified or deleted; every exact-key group found | Integrity test: unit count and content fingerprints unchanged after the job |
| Embeddings | Job is idempotent and resumable; re-run embeds 0 units | Test + run log |
| Retrieval | recall@10 reported on a human-written question set (target to be set after the first run, not before) | Evaluation tool, extended |
| Cross-book suggestions | Precision of `same` suggestions on 50 person-labelled pairs | Labelled sample |
| Contradictions | Every suggestion has both quotes; precision on a person-labelled sample | Labelled sample |
| Provenance | Every canonical entry and library edge traces back to units, passages and pages | Integrity check extended (audit R-23) |

Also recorded: embedding and LLM cost per book, job time, share of suggestions rejected by the reviewer.

## 6. Pilot data

The two books, a tutorial on latent-variable energy-based models and a survey of audio-visual foundation models, share almost no concepts. That suits within-book work (3.1–3.4). Cross-book synthesis (3.5–3.6) needs **one or two more books overlapping the EBM book**, for example a text on self-supervised or representation learning, so that the same ideas appear under different names.

## 7. Sequencing

| Step | Items | Needs |
|---|---|---|
| 1 | 3.0 commit graph viewer | — |
| 2 | 3.1 normalisation + 3.2 within-book canonical entries | One migration |
| 3 | 3.3 embeddings | Embedding provider decision; one migration |
| 4 | 3.4 retrieval + question set | Person writes the questions |
| 5 | Add 1–2 overlapping books (Phases 1–2 pipeline) | Books you own |
| 6 | 3.5 cross-book suggestions | Steps 3, 5 |
| 7 | 3.6 library relationships, contradictions, chapter-level relationships | Step 6 |
| 8 | 3.7 library graph | Steps 2, 6 |

Steps 1–2 need no model calls and no new credentials.

## 8. Out of scope for Phase 3

Skills, tools and agents (Phase 4+); automatic merging; Neo4j; fine-tuning; chat interface over the library (retrieval is exposed as a service and a search box only).

## 9. Decisions needed

1. **Order against the audit:** run Phase 3 alongside audit steps 2–6 (recommended: the work does not overlap), or finish the audit first.
2. **Embedding model:** Bedrock Titan Text Embeddings v2 (recommended, uses the existing Bedrock setup) or local Ollama.
3. **Additional books** for the cross-book pilot.

## 10. Progress

### Steps 1–2 (2026-11-29)

Implemented: `app/knowledge/normalise.py` (keys, Schwartz-Hearst acronym definitions, per-book glossary),
`database/models/canonical.py` + migration `7c2e4a1b9d30`, `app/services/canonical_service.py`, the **Canonical**
screen (`app/ui/canonical.py`), tests in `tests/test_knowledge_normalise.py` and `tests/test_canonical.py`.

Differences from §4:

* **One entry per (book, key), whatever the knowledge type.** §3.2 proposed separate entries per type. On the real
  data most groups are the same idea extracted as concept, principle and method at once (the redundancy the Phase 2
  evaluation found), so a reviewer needs to see them together. Each member still shows its type.
* **A separate screen instead of a tab** on the Knowledge screen, which has no tabs; this leaves that screen and its
  tests untouched.
* **No `acronym_only` review flag.** Acronyms a book never spells out are listed in the grouping report instead,
  which avoids changing the review-flag CHECK list.
* Only parenthetical *acronyms* are ignored in keys; other parentheticals are kept ("(minimization form)" and
  "(marginalization form)" name different equations).

Result on the development database (migration checked on a `pg_dump` copy first, since the app held connections):

| Book | Units | Entries | Groups of 2+ | Units in them | Acronyms never spelled out |
|---|---|---|---|---|---|
| Introduction to Latent Variable EBMs | 456 | 327 | 56 | 185 (41%) | AI, EyeQ, ML, NLLB-200, PDE |
| Audio-Visual Intelligence survey | 196 | 148 | 28 | 76 (39%) | VQ-VAE |

All memberships are `suggested`; no unit was modified. Two concepts already appear in both books
(generative adversarial network, convolutional neural network): the first cross-book candidates for step 6.

### Step 3: embeddings (2026-11-29)

Implemented: `knowledge_unit_embeddings` (migration `8d3f5b2c0e41`), `app/embeddings/providers.py` (Titan Text
Embeddings v2 through Bedrock `InvokeModel`, 1024 dimensions, normalised, throttling retried),
`app/services/embedding_service.py` (idempotent `embed_book`, `coverage`, `neighbours`, `nearest`),
`python -m tools.embed_knowledge`, tests in `tests/test_embeddings.py`.

Differences from §4: the vector column is untyped (several models side by side; the dimension is checked against a
column) and there is **no HNSW index yet**. An exact scan over a few hundred vectors per book is fast; the index
(per model, on `embedding::vector(n)`) is added when a library reaches tens of thousands of units. There is no
button on a screen: embedding runs from the command line, and the search screen of step 4 will show coverage.

Result: all 652 units of both books embedded (`bedrock:amazon.titan-embed-text-v2:0@1024`), no failures.
The Latent EBM book reported 23,573 input tokens (one unit had been embedded in a one-unit trial first).

What the vectors say about the step 2 groups (cosine similarity, pairs within one book):

| Pairs | n | Median | Spread |
|---|---|---|---|
| In the same canonical group | 442 | 0.863 | 10th percentile 0.583, minimum 0.176 |
| In different groups | 122,408 | 0.100 | 90th percentile 0.263, 99th 0.556, maximum 0.957 |

* The title rules and the vectors agree: grouped units are far more similar than any other pairs.
* The least similar grouped pairs are the same topic in different roles (the concept "PCA" and a worked PCA
  example, 0.18): correct as a topic group, and a reason to keep the type visible to the reviewer.
* The most similar *ungrouped* pairs (0.91–0.96) are the same claim under different titles, mostly an evidence
  unit restating a principle ("score matching" / "score matching is a regularization technique…"). The title
  rules cannot catch these; embeddings can (step 6, and within a book as well).
* Across books: the survey's "Generative Adversarial Networks (GANs)" finds the EBM book's "GAN" (0.79) and its
  GAN framework (0.76); "self-supervised learning (SSL)" finds "Self-Supervised Representation Learning" (0.59);
  "Diffusion models" finds nothing above 0.30, correctly, since the EBM book does not cover them.

Provisional thresholds for step 6, to be checked against a labelled sample: ≥ 0.75 strong candidate, 0.50–0.75
uncertain (sent to the model pair check), < 0.50 not a candidate.

### Step 4: semantic retrieval (2026-11-29)

Implemented: `app/services/search_service.py` (question → Titan vector → nearest units, grouped by canonical
entry, with filters by book, type, review and source status, and a minimum similarity), the **Search** screen
(`app/ui/search.py`; each result shows its units, pages, chapter › section, source status and quote, and links
to the source passage), the retrieval evaluation (`app/evaluation/retrieval.py`,
`python -m tools.evaluate_retrieval`), a **draft** question set `evaluation/retrieval/library_v1.json`, and
tests in `tests/test_search.py`.

Design points:

* **Grouping on the page.** Results are ideas, not units: the units of one canonical entry are one result. The
  first idea that does not fit on the page ends the scan, so a result lists its units that are closer than that
  idea; the rest of its group is counted ("n more units in this group"). A rejected member is a result of its own.
* **Relevance by name, not id.** A question lists relevant *items*, each a list of alternative names; an item is
  found when a result's canonical key, or the key of one of its units' titles, matches (with the book's acronyms).
  Datasets survive re-extraction, which changes unit ids.
* **The question set is a draft written by the assistant** from the extracted titles. Every report of it is
  labelled as a draft and as not a quality figure. A person has to review it (§5, audit R-12).

First run (draft dataset, 17 questions, k = 10): recall@10 0.63, MRR 0.64, hit@1 0.53, **not a quality figure**.
Reading the misses shows the draft's relevance lists are the weak part, not the ranking: for "how is a waveform
turned into a time-frequency picture" the results at ranks 2 and 5 ("Short-Time Fourier Transform (STFT) and
log-Mel spectrogram", "time-frequency representations") are relevant but not listed under those names; for
"what stops collapse" "Energy collapse in multimodal models" is at rank 10. Exact-name matching is strict by
design, so the reviewed set should list every name a reader would accept.

Observed while testing: the same idea in two books is still two results (the survey's GANs and the EBM book's
GANs are results 1 and 2 for "How do GANs work?") until step 6 links them; some hits come from structural text such
as the EBM book's list of acronyms (Phase 2 limitation 7), and their source can be `invalid`. The
"Verified sources only" switch hides them.

### Step 6: the same idea across books (2026-11-29)

Implemented: `canonical_links` (migration `9e4a6c3d1f52`), `app/knowledge/pair_judge.py` (prompt `pair-1.1.0`),
`app/services/library_link_service.py`, `python -m tools.link_books`, the **Across books** view of the Canonical
screen, tests in `tests/test_library_links.py`.

How it works: each book-level entry gets the normalised mean of its members' unit vectors. Candidates are entries of
different books among each other's 3 closest with similarity ≥ 0.45, plus every pair with the same name. A same name
(same key, or one book's acronym for the idea being the other book's name for it) is linked `same` by rule; every
other candidate is judged by a chat model: `same`, `broader`, `narrower`, `related` or `different`, with a
one-sentence reason. Every link is a suggestion; `different` verdicts are kept so a pair is paid for once. Ideas
shared by books are the connected components of non-rejected `same` links, computed when read.

Differences from §4: one link table instead of `library`-scope entries plus a separate `library_relationships`
table. Links carry the hierarchy (broader/narrower) and the association (related), and shared ideas are derived
from them, so nothing can fall out of step. The `library` scope of `canonical_entries` stays unused. Contradiction
detection (§3.6) is not part of this step.

Thresholds: entry vectors (means) are less similar across books than single units, so the 0.75/0.50 bands of step 3
did not carry over. Only 12 cross-book pairs reach 0.50 and 62 reach 0.40. Every candidate goes to the model
instead, at 0.45 and the 3 closest per entry, which is cheap at this size.

Result on the two books (Claude Haiku 5.5 on Bedrock, 28 pairs, about 20k input and 9k output tokens):

| Relation | Links | Examples |
|---|---|---|
| same | 1 (by name) | GANs ↔ GANs |
| broader / narrower | 8 | EBM-book "Contrastive methods" *broader than* survey "Multi-Modal Contrastive Learning"; "self-supervised learning (SSL)" *broader than* "Self-Supervised Representation Learning"; "Generating contrastive samples with GANs" *narrower than* GANs |
| related | 13 | "Self-supervised pretraining" ~ "Self-supervised objectives" |
| different | 7 | "omni-modal" (many input types) vs "multimodal" (several possible predictions): same word, different meaning |

Two problems found and fixed on the way:

* Bedrock rejects `temperature` for Claude Haiku 5.5 with "`temperature` is deprecated for this model", which the
  provider's field-refusal handling did not recognise. Every call failed. The handling now recognises this wording
  (`app/extraction/bedrock.py`); this also affects extraction runs with that model. A run now stops after 5 failures
  in a row.
* With prompt `pair-1.0.0` one verdict contradicted its own reason (it said *narrower* while explaining that A was
  the general idea). Prompt `pair-1.1.0` asks for the reason first and restates the direction rule; on the re-run all
  eight broader/narrower verdicts agree with their reasons. The 28 links from 1.0.0 were removed before re-judging.

Not measured yet: the precision of the verdicts. That needs a person to confirm or reject the suggestions on the
screen; the share rejected is the first quality signal for this step.

### Step 7: relationships within a book, from meaning (2026-11-29)

Implemented: `unit_pair_checks` (migration `a1f7d4e2c8b3`), `app/knowledge/relation_judge.py` (prompt
`rel-pair-1.1.0`), `app/services/relationship_suggestion_service.py`, `CanonicalService.join_same_idea`,
`python -m tools.suggest_relationships`, the **Relationships** screen (`app/ui/relationships.py`), tests in
`tests/test_relationship_suggestions.py`.

How it works: candidates are each unit's 2 nearest units of the same book with similarity ≥ 0.6, leaving out pairs in
one canonical group and pairs already related. The model sees both units with their source passages and only the
relationship types the type rules allow for that pair, in either direction, plus `same_idea` and `none`. A relationship
goes through `RelationshipService` (type rules, duplicates): `extracted` when the model quoted at least 5 words found
verbatim in one of the two source passages (that passage becomes the evidence), otherwise `ai_suggested` with a review
flag. `same_idea` is not a relationship: the unit from the smaller group moves into the other's group as a model match
(still a suggestion, with the model's reason, shown on the Canonical screen). Every verdict, including `none`, is kept
in `unit_pair_checks`, so a pair is judged once.

Result (Claude Haiku 5.5, 381 pairs, about 640k input / 170k output tokens):

| | EBM book | Survey |
|---|---|---|
| Relationships with a verified quote | 107 | 30 |
| Relationships suggested (flagged) | 85 | 28 |
| Same idea → regrouped | 52 verdicts, 46 units moved | 40 verdicts, 33 units moved |
| No relationship | 16 | 7 |
| Canonical groups of 2+ after regrouping | 56 → 81 | 28 → 45 |

Typed relationships in the EBM book: supports 25, derived_from 22, illustrates 19, depends_on 16, describes 15,
applies_to 13, example_of 12, implements 7, part_of 7; related_to 56 (about a quarter, down from a third in the
first sample). Phase 2 had found 6 relationships for the whole library.

What the first sample changed: without a `same_idea` answer, the closest pairs (an evidence unit restating a
principle, two principles with different titles) came back as `related_to` or `supports`: missed duplicates, not
relationships. With it, 24 of the 40 closest pairs were judged the same idea and `related_to` fell from 13 to 3. The
40 relationships of prompt 1.0.0 (unreviewed) were removed and re-judged.

Problems found and fixed:

* Moving a unit could empty its old group, and deleting that group deleted its cross-book links (29 → 19). An emptied
  group's links now move to the group that received the unit (direction kept), and the 4 pairs that were really lost
  were re-judged by `tools.link_books` (23 links now).
* The models' reasons said "Unit A" / "Idea B". Reasons are now stored with the titles in their place
  (`name_sides`), and the reasons stored this session were rewritten the same way. Bare "A"/"B" are left alone.
* Re-grouping by title (`canonicalise_book`) no longer moves a membership made by a model or by hand.

Not done in this step: contradictions *across* books (§3.6). Within a book `contradicts` is offered when the type rules
allow it, and the model chose it for none of the 381 pairs. Across books the two current books barely overlap; this
waits for step 5. Quality is not measured: the review decisions on the Relationships and Canonical screens are the
first signal.

### Step 8: the library graph (2026-11-30)

Implemented: `LibraryGraphService` / `build_library_graph` in `app/services/knowledge_graph_service.py`, a
**Library** view on the Graph screen, tests in `tests/test_knowledge_graph.py`.

The library is drawn with the same 3D view as one document: each book is a root, its ideas (book-level canonical
entries, coloured by their most common knowledge type) hang below it, and golden links run across. These are the
relationships between units, lifted to the ideas that contain them (several becoming one link that lists their
types, and links inside one idea dropped), and the links between books (`different` and rejected ones left out).
Filters: books, the vague "related" links, reviewed only (approved relationships, confirmed links), and ideas without
links. NetworkX measures what the drawing shows: clusters (connected components), the most connected ideas, the
ideas linked to another book, and per book how many ideas are linked.

On the two books, everything still being a suggestion:

| | Value |
|---|---|
| Ideas with at least one link | 251 of 398 (EBM 182 of 283, survey 69 of 115) |
| Links inside books / across books | 217 / 17 |
| Clusters / largest | 62 / 27 ideas |
| Most connected | "Inference in latent variable EBMs" (7), "energy function", "energy-based models (EBMs)", "Self-Supervised Representation Learning" (6) |
| Bridges between the books | self-supervised learning, GANs, contrastive learning, perception |
| Without "related" links | 200 ideas, 143 links inside books, 7 across |

## 11. Phase 3 summary (2026-11-30)

Done: title normalisation and canonical groups (steps 1–2), embeddings (3), semantic search with a retrieval
evaluation harness (4), the same idea across books (6), relationships within books from meaning (7) and the library
graph (8). Every grouping, link and relationship a rule or a model produced is a **suggestion** with its reason; the
Canonical, Relationships and Search screens are where a person confirms or rejects them, and nothing has been
reviewed yet.

Open, in order of value:

1. **Review.** Confirm or reject a sample on the Canonical (within and across books) and Relationships screens. The
   rejection rates are the first quality figures for steps 2, 6 and 7; review the draft question set
   `evaluation/retrieval/library_v1.json` before quoting retrieval numbers.
2. **Step 5: one or two books overlapping the EBM book**, then re-run `embed_knowledge`, `link_books` and
   `suggest_relationships`; cross-book synthesis and cross-book contradictions can only be judged then.
3. The audit roadmap (steps 2–7 of `docs/audit/STAGE2_ROADMAP.md`), above all R-09 (truthful `verified`), R-10
   (stable passages; re-extraction otherwise duplicates units, which Phase 3 would then re-group) and R-11 (review
   history, which Phase 3's decisions would also use).
4. The sample-book structure tests read whichever PDF comes first in `storage/original` and fail on the current one;
   they should use a fixed fixture.
