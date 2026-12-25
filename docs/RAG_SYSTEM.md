# RAG pipeline

How documents are ingested and how evidence reaches the writer. The agents that use this pipeline are described in [ARCHITECTURE_AGENT.md](ARCHITECTURE_AGENT.md). Retrieval is shared by every chat strategy and by the benchmark.

## Ingestion

`sample-data`, `upload` and `batch` share the same document preparation.

- **PDF:** parsed by pypdf in a separate process with a time limit. Page boundaries are kept. A PDF without text is rejected because there is no OCR.
- **CSV:** requires `title`, `snippet` and `category`; `source` is optional.
- **Uploads:** parsed from a temporary copy, which is then deleted. The original file is not kept.
- **Chunks:** long text is split by characters (`MAX_INGESTED_SNIPPET_CHARS`, 5,000 by default) with an overlap of up to 150 characters. Each chunk stores its owner, visibility, page, file name and a stable ID.
- **Embeddings:** requested in batches and validated for count, dimension and values. If they fail, documents are still written in text-only mode, reported through `warnings` and `embedded_count`.

A successful ingestion means that MongoDB accepted the write. Atlas indexes synchronize later.

## Who can see a document

| Setting | Local default | Default elsewhere |
|---|---|---|
| `DOCUMENT_SCOPE_MODE` | `shared` | `owner` |
| `DOCUMENT_DEFAULT_VISIBILITY` | `shared` | `private` |

In `shared` mode **every signed-in user can search every document**, including private ones. In `owner` mode a user sees their own documents and those marked `shared`. `APP_ENV=development`, `local` and `test` count as local. Set both values explicitly before opening a local setup to other people.

## Retrieval

Text and vector searches run in parallel with the same query and owner.

```mermaid
flowchart LR
    Q[Research query] --> T[Atlas text search]
    Q --> E[Query embedding]
    E --> V[Atlas Vector Search]
    T --> F[RRF fusion and deduplication]
    V --> F
    F --> R[Reranking]
    R --> C[Excerpt selection]
```

1. **Text:** Atlas Search over title, snippet and category, at most five hits.
2. **Vector:** in `owner` mode, access filters are applied before the nearest neighbors are selected.
3. **Fusion:** Reciprocal Rank Fusion (RRF) combines the two rankings and keeps at most eight results. A document gets one vote per branch.
4. **Reranking:** by shared words, plus cosine similarity when `SEMANTIC_RERANKER_ENABLED=true`. At most `MAX_RAG_DOCUMENTS` remain.
5. **Excerpt selection:** keeps the sentences sharing the most words with the query, wherever they are in the chunk. Position only breaks ties. Text without punctuation is split so that it can be selected too.

`retrieval_status` is `ok`, `degraded` when one branch fails, or `unavailable` when both fail. Results from the working branch are kept. `retrieval_latency_ms.parallel_search` is the real combined time; do not add up the branch durations.

These steps make no generation call. Query embeddings are separate network calls and count toward the daily provider limit.

## From evidence to answer

A document search returns excerpts of at most 500 characters. `read` and `compare` fetch full chunks after checking access again. Before writing, every source is reduced around the user's question and the researchers' search queries, so that all sources fit in `MAX_RAG_CONTEXT_CHARS`. The writer sees only these excerpts, and the numbered sources refer to exactly the same text.

Local checks then require at least one citation and reject unknown labels. `[1]`, `[1, 2]` and `[n2, n4]` are accepted. `CITATION_SUPPORT_REQUIRED=true` also requires shared words between the answer and its sources. Failures are reported as `citations_missing`, `citations_invalid` or `citations_unsupported`. These checks do not prove that a claim is true.

## Web search

`rechercher_web` calls Tavily and needs `TAVILY_API_KEY`. It runs in `web` and `mixed` modes. In `auto` mode the autonomous agent decides. The specialist strategy uses it only when the question contains words such as "web", "internet" or "online", unless `AGENT_LLM_PLANNING=true`.

Recent-news questions use Tavily's news topic with a one-week window (one day for "today", one month when requested). Questions containing a year are not restricted. Web results are never stored in MongoDB.

## Indexes and migration

```sh
cd backend
.venv/bin/python -m app.evaluation.index_health
.venv/bin/python -m app.evaluation.index_health --vector-definition
```

The first command is a read-only check; the second prints the expected vector index. The index must declare `embedding` with the dimension in `EMBEDDING_DIMENSIONS`, and `owner_id` and `visibility` as filter fields. Documents and queries must use the same embedding model. See the [MongoDB documentation](https://www.mongodb.com/docs/vector-search/query/aggregation-stages/vector-search-stage/).

Reingesting changed files or changing chunk settings does not remove old chunks. To migrate safely:

1. Create a new collection with both indexes.
2. Ingest the original files from the correct owner accounts.
3. Wait for the indexes, then compare counts and evaluation results.
4. Switch `MONGODB_COLLECTION` and keep the old collection for rollback.

## Current limitations

- No OCR and no reliable reconstruction of PDF tables or columns.
- Chunks can exceed the 512-token input of `bge-small-en-v1.5`, so the vector may not represent the end of a chunk.
- This embedding model targets English, and word matching splits accented words. French retrieval is weaker.
- A new version of a file is added next to the old one, and a single document cannot be deleted.
- With the specialist strategy, researchers do not see the conversation history, so a follow-up question must be understandable on its own.
