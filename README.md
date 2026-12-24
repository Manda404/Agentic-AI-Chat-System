# Agentic RAG Platform

A document and web research assistant with **separate evidence researchers and one writer**.
Hugging Face serves generation/embeddings, MongoDB Atlas stores authorized documents,
Tavily supplies public web excerpts, and LangGraph orchestrates bounded execution.

## 1. Autonomous agent (default)

With `CHAT_STRATEGY=autonomous`, one agent works in a loop: it decides the next step, runs it,
looks at the result and continues until the evidence is sufficient. It can search documents or
the web, read, compare, ask the user for a clarification, or stop. A writer then answers with
citations, and a verifier can send the agent back to research. Each question uses at most
`AUTONOMOUS_MAX_LLM_CALLS` model calls (10 by default). Its limits and privacy rules are in the
[architecture guide](docs/ARCHITECTURE_AGENT.md).

**Team of agents (`CHAT_STRATEGY=team`, optional).** A lead splits the question into one to three
sub-questions. One researcher per sub-question works in parallel. A judge checks the evidence of
each part and sends back only the researcher concerned. After writing, an evaluator checks the
answer sentence by sentence; unsupported sentences are corrected or removed. It uses at most
`TEAM_MAX_LLM_CALLS` calls (14 by default) and has only been tested with simulated model answers.

The rest of this section describes `CHAT_STRATEGY=specialist`, a fixed path with fewer calls.

| Role | Implementation | Exclusive responsibility |
|---|---|---|
| Source planning | `SourcePlanningAgent` | Select documents, web or both and prepare queries. Explicit modes/local routing are free; LLM planning is optional. |
| Document researcher | `DocumentaryResearchAgent` | Choose searches, reads or comparisons in authorized documents; return evidence only. |
| Web researcher | `WebResearchAgent` | Search/reformulate through Tavily and select public evidence; no document tools or private history in its prompt. |
| Writer | `WriterAgent` | Assemble the evidence and generate the sole final answer with citations. No research tools. |
| Verifier | `EvidenceVerificationAgent` | Optionally check claims against evidence and request a targeted writing correction. Never writes the answer. |

Researchers cannot emit an answer: their schema only permits `search`, `read`,
`compare` or `finish`. Allowed actions are additionally restricted by source and
available evidence. On `finish`, `selected_ids` can select discovered evidence.
When the decision limit is reached, the collected excerpts pass directly to the writer.
Source cleanup, citation checks, redaction and budgets are technical services, not autonomous agents.

```mermaid
flowchart TD
    Q[Question and source mode] --> P[Source routing or optional LLM planner]
    P -->|Documents selected| D[Document researcher]
    P -->|Web only| W[Web researcher]
    D -->|Mixed request| W
    D -->|Documents only: evidence| R[Writer]
    W -->|Evidence| R
    R --> V{LLM review enabled?}
    V -->|No| C[Local citation and safety checks]
    V -->|Yes| A[Verifier]
    A -->|Approved| C
    A -->|One revision within remaining budget| R
    A -->|Rejected or missing evidence| X[Abstention]
    C --> F[Answer or abstention]
```

Researchers run sequentially in mixed requests to share one hard budget. They never
receive each other's excerpts. The writer receives a bounded, interleaved evidence
context with stable numeric labels, source types and missing-source indicators.
A web-only request never searches MongoDB. Documents-only mode cannot be overridden
by the planner. Explicit web/mixed requests use the specialist workflow even when
`CHAT_STRATEGY=baseline`, rather than silently searching only documents.

## 2. Modes and budgets

These settings apply to `CHAT_STRATEGY=specialist`, except the last two, which are shared:

| Setting | Default | Behavior |
|---|---|---|
| `AGENT_MAX_LLM_CALLS` | `6` | Hard shared per-question cap, including failed attempts, planning, research, writing and review |
| `AGENT_LLM_PLANNING` | `false` | Optional LLM planner for auto mode; explicit modes always bypass it |
| `AGENT_LLM_VERIFICATION` | `false` | Optional independent LLM review; local checks always run |
| `LLM_MAX_OUTPUT_TOKENS` | `768` | Per-generation output ceiling |
| `PROVIDER_DAILY_REQUEST_LIMIT` | `50` | Shared HF daily attempts, generation and embedding batches; zero blocks all |

Each researcher has at most **two decisions and two tool actions** per request.
Budget is reserved for the writer, optional verifier, and a web decision when mixed.
Without LLM planning/review, a single-source path takes at most 3 calls and a mixed
path at most 5. Enabling optional stages still cannot exceed the shared cap.
One writing correction is allowed only when both rewriting and re-review fit in
the remaining budget. Missing evidence causes explicit abstention instead of an
unbounded research retry. No evidence means no writer call. Missing Tavily in a
web-only request causes no researcher or writer LLM call.

- `documents`: authorized documents only.
- `web`: public web only; requires `TAVILY_API_KEY`.
- `mixed`: documents and public web.
- `auto`: local conservative source routing (explicit web/internet words, document
  references) or optional LLM planning. Use explicit modes when source choice matters.
- `general`: one direct answer without research.

The frontend exposes explicit web/mixed choices in both agent modes, displays the
call ceiling and streams public progress. `POST /api/v1/chat/stream` emits progress,
then result/error; disconnect cancels work. `/chat` retains its JSON interface.

`baseline` remains the one-generation document comparison workflow.
The older `agent` and `multi_agent` strategies were removed; the backend refuses to start with them.

## 3. Tools and evidence

Document research uses `rechercher`, `lire_passage` and `comparer_passages`; web
research uses only `rechercher_web`. Server code supplies owner scope and validates
discovered IDs. Reading/comparing documents rechecks current access. Web excerpts
are returned with public URLs; no arbitrary page fetch is available.

Document retrieval runs text and vector branches in parallel, fuses with RRF,
reranks and compresses. Query embeddings are reused within retrieval. A comparison
is one action with up to two document reads; it reports numeric differences,
not a semantic contradiction verdict. Tavily/embedding calls have their own costs.

The verifier uses `evidence_check` for citation and numeric hints before its LLM
decision. Local citation validation always examines the final writer output;
LLM approval cannot override invalid citation labels. None of these tests proves
factual truth; real quality requires annotated evaluation questions.

## 4. Cost and privacy limits

Startup and `/health` never call the LLM. Tests use provider doubles. The daily
SQLite counter survives local process restarts and is shared by workers using the
same file (`backend/.usage/provider.sqlite3`); unavailable storage blocks calls.
Ephemeral hosting replacement resets a local file, and independent hosts need a
shared persistent budget store. A request cap is **not a monetary/free-tier guarantee**.
It does not cover Tavily. Ollama generation is exempt, but HF embeddings are not.

The web worker does not receive document passages or conversation history. A user
question or LLM-generated query can still contain sensitive text: this is not a
complete data-loss-prevention system. Documents-only mode prevents web calls.
Default local storage permissions and source limits remain configurable.

## 5. Technology and repository layout

| Element | Technology or location |
|---|---|
| Chat, uploads and diagnostics | Next.js — `frontend/` |
| API and authentication | FastAPI — `backend/app/routers/` |
| Main orchestration | LangGraph — `backend/app/workflows/chat_workflow.py` |
| Specialist orchestration | `backend/app/workflows/specialist_workflow.py` |
| Evidence workers and writer | `backend/app/agents/documentary_research_agent.py`, `web_research_agent.py`, `writer_agent.py` |
| Retrieval pipeline shared with evaluation | `backend/app/services/retrieval_pipeline.py` |
| Generation and embeddings | Hugging Face |
| Documents, vectors and indexes | MongoDB Atlas |
| Web search | Tavily |
| History and authentication storage | Redis |

PDF/CSV ingestion extracts text, splits it into fragments and prepares embeddings before writing to MongoDB. Fragments retain owner, source and page metadata when available. Embedding failures are reported; writing documents does not guarantee that Atlas indexes are immediately ready.

## 6. Local setup

Prerequisites: Python 3.12, Node.js/npm, Redis, a MongoDB Atlas cluster and Hugging Face access. Tavily is optional.

1. Copy `backend/.env.example` to `backend/.env` and `frontend/.env.example` to `frontend/.env.local` only if those files do not already exist.
2. Set the variables below. To run without remote observability, set `LANGFUSE_ENABLED=false`.
3. Create Atlas Search and Vector Search indexes using the configured names. The embedding model, vector dimension and index definition must match.
4. Install and start:

```sh
make install
make run
```

`make run` (also available as `make dev`) starts both services in the foreground.
Press Ctrl+C, or run `make stop` from another terminal, to stop both services.
After editing `backend/.env`, run `make stop` followed by `make run`.
These commands manage only the services started by `make run`; stop any older,
individually started servers in their original terminals first. Redis must be
started separately. `make backend` and `make frontend` remain available for
running the services individually.

| Backend variable | Purpose |
|---|---|
| `LLM_PROVIDER=huggingface` | Selected generation provider |
| `CHAT_STRATEGY=autonomous` | Autonomous loop; `team`, `specialist` and `baseline` are the alternatives |
| `AUTONOMOUS_MAX_LLM_CALLS=10` | Hard cap per autonomous question, from 4 to 20 |
| `PROVIDER_BUDGET_PATH` folder | Also holds `traces.sqlite3`, the data of the `/observability` page |
| `TEAM_MAX_LLM_CALLS=14` | Hard cap per team question, from 8 to 24 |
| `PROVIDER_DAILY_REQUEST_LIMIT=50` | Shared daily HF request ceiling; zero blocks all |
| `PROVIDER_BUDGET_PATH` | SQLite counter file; use persistent storage for durable limits |
| `LLM_MAX_OUTPUT_TOKENS=768`, `MAX_HISTORY_CHARS=2000` | Output and history limits |
| `HUGGINGFACE_API_KEY` | Hugging Face account key |
| `HUGGINGFACE_MODEL` | Generation model available to the account; `MODEL_*` overrides are optional |
| `MODEL_EMBEDDING`, `EMBEDDING_DIMENSIONS` | Embedding model and vector dimension |
| `MONGODB_URI` | MongoDB Atlas connection |
| `REDIS_URL` | Redis connection |
| `AUTH_SECRET_KEY` | Environment-specific authentication secret |
| `TAVILY_API_KEY` | Enables web search (`web` and `mixed` modes, or explicit web wording in `auto`) |
| `DOCUMENTARY_AGENT_TIMEOUT_SECONDS` | Global team timeout, 90 seconds by default |

The frontend uses `NEXT_PUBLIC_BACKEND_URL`. Defaults: frontend at `http://localhost:3000`, backend at `http://localhost:8000`. Provider keys remain on the backend. Restart it after changing its `.env`.

Sign in, upload a text-based PDF or compatible CSV, then ask about the document. To test web research, keep `CHAT_STRATEGY=autonomous`, configure Tavily, restart and select Web only or Documents and web.

For Render, [render.yaml](render.yaml) describes the backend. Enter secrets in Render's environment settings, including Hugging Face and Tavily keys: the local `.env` is not transferred automatically.

## 7. Testing and evaluation

Local tests use provider doubles to verify collaboration, permissions, citations, budgets, failures, parallel search and request isolation.

```sh
APP_ENV=test LANGFUSE_ENABLED=false LANGFUSE_TRACING_ENABLED=false LOG_TO_FILE=false \
HUGGINGFACE_API_KEY='' TAVILY_API_KEY='' MONGODB_URI='' make test
```

For diagnostics and evaluation against real services:

```sh
cd backend
.venv/bin/python -m app.evaluation.index_health
.venv/bin/python -m app.evaluation.retrieval_benchmark --verbose
.venv/bin/python -m app.evaluation.compare_workflows
```

Index diagnostics are read-only. The retrieval benchmark requires the ingested reference corpus and ready indexes; in owner mode, supply `--owner-id <corpus-owner>`. The workflow comparator retains answers, latency and counters to compare the simple baseline with the autonomous agent. Real evaluations call configured providers.

**Passing tests does not prove factual accuracy.** Citation checks and LLM review do not replace independently annotated business questions. Measure real parallel-search latency and the benefit of collaboration on the target corpus.

## 8. Limitations and documentation

This remains a learning prototype: no OCR for scanned PDFs, character-based chunking, incomplete file-version replacement and limited context capacity. Quality also depends on the configured models and their ability to follow JSON contracts.

Project-authored interface text, diagnostics, documentation and default response instructions are in English. Imported content and multilingual regression fixtures retain their original language. Existing tool identifiers and documentation paths remain stable for compatibility.

- [Collaborative architecture and agent contracts](docs/ARCHITECTURE_AGENT.md)
- [Agents and code components](docs/AGENTS.md)
- [Step-by-step operation](docs/FONCTIONNEMENT.md)
- [RAG, parallel search, ingestion and indexes](docs/RAG_SYSTEM.md)
- [Evaluation and metric limitations](docs/EVALUATION.md)
- [Deployment](docs/DEPLOYMENT_FREE.md)

Project created by Manda Surel.
