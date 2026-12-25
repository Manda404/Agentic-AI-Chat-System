# Evaluating the project

Keep three questions separate: does the code behave correctly, does retrieval find the right evidence, and are the answers true? Only the first is covered today by automated tests.

## 1. Tests without providers

```sh
APP_ENV=test LANGFUSE_ENABLED=false LANGFUSE_TRACING_ENABLED=false LOG_TO_FILE=false \
HUGGINGFACE_API_KEY='' TAVILY_API_KEY='' MONGODB_URI='' make test
```

MongoDB, Redis, Tavily and the model are replaced by doubles. The suite covers accounts and uploads, ingestion, owner isolation, parallel retrieval, excerpt selection, source routing, permissions, call budgets, citations, abstention, timeouts and provider failures. It does not measure answer quality.

## 2. Indexes and retrieval

```sh
cd backend
.venv/bin/python -m app.evaluation.index_health
.venv/bin/python -m app.evaluation.retrieval_benchmark --verbose --k 5
```

`index_health` is read-only. It checks index status, dimensions, filter fields and embedding provenance.

The benchmark uses Atlas and Hugging Face. Ingest the sample CSV first and wait for the indexes. In owner mode, add `--owner-id <corpus-owner>`. It reports Precision@k, Recall@k, MRR and NDCG@k for text search, fusion and reranking. A provider failure stops it instead of producing misleading scores.

Its ten questions are easy, in English and labeled by title. They say little about real PDFs, French questions, excerpt selection or generated answers.

## 3. Comparing the agents with the simple RAG

```sh
cd backend
.venv/bin/python -m app.evaluation.compare_workflows --cases cases.json --owner-id <corpus-owner>
```

This runs `baseline` (one generation) and `autonomous` on the same cases, alternating their order. Add `--strategy team` or `--strategy specialist` to compare another one. In the output, the agent strategy is labeled `agent`. It keeps answers, statuses, latency and call counts. Conversations stay in memory, but questions and passages are sent to the configured providers.

`cases.json` is a list of `EvaluationCase` objects:

```json
[{"name": "contract_penalty", "message": "What is the late delivery penalty?",
  "expected_route": "rag", "mode": "documents", "expect_sources": true, "expected_status": "answered"}]
```

Use `"expected_status": "abstained"` when the documents do not contain the answer. Without `--cases`, six functional examples are used.

`contracts_passed` checks the route, status and citations. It is not a correctness score: responses report `factuality_evaluated=false`, and the optional verifier is not an independent judge.

## What is still missing

Whether the agents answer better than the simple RAG has not been measured. The next step is a versioned set of about 30 questions on real documents, in French and English, with:

- the expected answer, document and page;
- questions whose answer is absent;
- tables, paraphrases and access-control cases.

Annotate answers independently of the system. Compare correctness, citation support, wrong and excessive abstention, Recall@k, latency and provider calls. Keep some questions out of tuning, and change one thing at a time.
