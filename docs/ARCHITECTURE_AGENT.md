# Agent architecture

## Autonomous strategy (default)

With `CHAT_STRATEGY=autonomous`, one agent chooses every step from what it already knows.

```mermaid
flowchart LR
    Q[Question] --> D[Decide]
    D -->|search, read, compare| A[Act]
    A -->|new evidence| D
    D -->|enough evidence| W[Write]
    W --> V[Verify]
    V -->|evidence missing| D
    V -->|wording to fix| W
    V -->|approved| L[Local checks]
    D -->|ambiguous request| U[Ask the user]
    D -->|nothing found| X[Abstain]
```

`AutonomousAgent` decides, `WriterAgent` writes and `EvidenceVerificationAgent` always reviews. The model chooses the steps; code in `autonomous_workflow.py` enforces the limits:

- **Budget:** at most `AUTONOMOUS_MAX_LLM_CALLS` calls (10 by default, 4 to 20). Two are always kept for writing and reviewing. After 60% of the time limit, research stops and writing starts.
- **Sources:** `documents` never uses the web and `web` never uses documents. `mixed` must try both before answering. At most three web searches per question.
- **Permissions:** the agent only sees labels such as `P1`. Reading a passage checks access again, and lost access stops the request.
- **Privacy:** once private passages or the conversation are visible to the agent, a web query keeps only words from the current question or from public web results. In `auto` mode the agent may send the question itself to the web; use `documents` to prevent this.
- **Progress:** a repeated search is not executed. One invalid decision can be retried; a second one ends the research.
- **Clarification:** the agent can ask one question before it has found evidence, but not twice in a row.

An answer rejected by the verifier is never published. The verifier is a model too, so approval does not prove that the answer is true.

## Team strategy

`CHAT_STRATEGY=team` is optional. It has been tested with simulated model answers only, so its answer quality is not measured.

```mermaid
flowchart LR
    Q[Question] --> P[Lead]
    P -->|ambiguous| U[Ask the user]
    P --> R1[Researcher 1]
    P --> R2[Researcher 2]
    P --> R3[Researcher 3]
    R1 --> J[Evidence judge]
    R2 --> J
    R3 --> J
    J -->|part not proven| R2
    J --> W[Writer]
    W --> E[Evaluator]
    E -->|evidence missing| R2
    E -->|sentence to fix| W
    E -->|accepted| L[Local checks]
```

| Role | Class | Responsibility |
|---|---|---|
| Lead | ResearchLeadAgent | One to three sub-questions with one source each, or one clarification |
| Researchers | Researcher (the autonomous loop) | Evidence for one sub-question; they do not see each other's passages |
| Evidence judge | EvidenceJudgeAgent | Each part is proven, incomplete or contradictory. Skipped when there is one part |
| Writer | WriterAgent | One answer that names the parts that are not proven |
| Evaluator | AnswerEvaluatorAgent | Classifies every sentence; the server rejects a review that skips one |

`team_workflow.py` enforces the limits. The autonomous rules on sources, permissions and web privacy also apply to each researcher. In addition:

- **Budget:** at most `TEAM_MAX_LLM_CALLS` calls (14 by default, 8 to 24) shared by all roles. Parallel researchers cannot spend the calls kept for the judge, writer and evaluator.
- **Follow-ups:** the judge can send researchers back once, and at most two follow-ups happen per question.
- **Privacy:** web queries are filtered when the lead has read a conversation, or when a researcher receives feedback from a reviewer.
- **Correction:** one correction or one repeated review. If unsupported sentences remain, they are removed and the answer says how many. An answer with no supported cited sentence, or one that hides a gap, is not published.
- **Failure:** if one researcher loses access to a passage or the provider fails, all researchers stop.

## Specialist strategy

`CHAT_STRATEGY=specialist` follows a fixed path with fewer calls. The source-specific researchers never
write final answers. WriterAgent is the sole answer generator.

| Graph node | Class | Responsibility |
|---|---|---|
| planner | SourcePlanningAgent | Honor explicit modes, or choose sources using local routing / optional LLM planning |
| documentary_research | DocumentaryResearchAgent | Authorized document search/read/compare and evidence selection |
| web_research | WebResearchAgent | Public Tavily searches/reformulations and evidence selection |
| writer | WriterAgent | One answer from both evidence bundles, with citations and gaps |
| verifier | EvidenceVerificationAgent | Optional independent review; approve, revise, request evidence or reject |

LangGraph conditionally executes only selected source workers. Mixed research is
sequential; the web prompt includes its public query and its own excerpts, never
private document evidence or conversation history. Explicit documents mode blocks
web regardless of question instructions. Writer receives both evidence bundles,
interleaved under one character cap. Each source is reduced around the question and the
researchers' search queries; citations map to precisely retained snippets.
Writer input contains structured evidence and allowed citation labels. Local validation
accepts individual `[1]` and grouped `[1, 2]` references, checking every label.
Rejection reasons are exposed in diagnostics and the final response without another LLM call.
Invalid researcher decisions are rejected locally. A worker with existing evidence
ends research and hands that evidence to the writer; otherwise it abstains. Recovery
does not execute the invalid action, accept a researcher draft, or retry generation.
Tool access revocation remains fatal. Diagnostics log error types without raw model text.
The writer canonicalizes numeric `n`-prefixed labels before validation, preserving
their numbers, including invalid ones. Researcher/writer prompts carry the UTC date.
Recent-news intent selects a local Tavily news/time-range policy from the original
question, so a reformulated query cannot drop the selected freshness filter.

### Decisions and tools

ResearchDecision permits search(query), read(passage_ids), compare(passage_ids)
or finish(selected_ids). Unknown fields and final answers are rejected. Tools
available to a web worker are search and finish only. Read/compare require
discovered IDs and fresh permission checks; a revoked passage stops publication.
No model can supply owner_id, filters, shell commands or arbitrary URL fetches.
No instruction embedded in evidence is authorized to alter these constraints.

Two researcher decisions are allowed; a successful final search automatically
hands its evidence to the writer without another evidence-summary generation.
The writer does not call tools or conduct searches. The verifier uses local
EvidenceCheckTool diagnostics plus semantic LLM review. Numeric differences are
hints, not proof of truth or contradiction.

### Budgets and correction

AGENT_MAX_LLM_CALLS=6 is a hard request-wide cap. AGENT_LLM_PLANNING=false and
AGENT_LLM_VERIFICATION=false are economical defaults; local source routing and
publication checks are always available. Explicit source modes skip the planner
LLM even when enabled. Research reserves calls for writing/review and the second
source in a mixed request. Failed calls consume the same cap.

One source without optional stages costs at most 3 LLM calls; mixed costs at most
5. With planning/review the shared cap still applies. One writing correction is
allowed only if rewrite and re-review both fit. A missing-evidence verdict does
not launch another research cycle; it produces an explicit abstention. Timeouts,
invalid actions, missing evidence or budget failures cannot publish an unchecked
draft. The 90-second global timeout includes every stage.

Provider daily limits are separate and cover HF embeddings as well as generation;
Tavily is not part of that monetary/request budget. No startup probe is sent.

### Diagnostics and validation

Public progress is streamed over SSE. evaluation.calls_by_role records real
attempts; specialist_workflow records cap and optional stages. source_status
shows which sources were requested and usable. Agent outputs from researchers
contain only evidence counts, not another generated answer. Detailed evidence
comes from tool observations and the final source list. Citation checks and secret
filtering apply after writing and optional review. factuality_evaluated=false
remains explicit in local diagnostics.

Tests cover document/web/mixed paths, no corpus search in web-only mode, private
history isolation, selected evidence, malformed actions, exact call budgets,
writer reservation, optional planning, revision without new research, rejection,
timeout, concurrency and provider failures. Provider tests use doubles.

## Compatibility

baseline remains a simple comparison: retrieval, one generation, then local checks.
Explicit web/mixed modes route through specialist even with CHAT_STRATEGY=baseline.
The older agent and multi_agent strategies were removed; the backend refuses to start with them.
The CLI comparator compares baseline with autonomous, or with team or specialist using --strategy. See [RAG_SYSTEM.md](RAG_SYSTEM.md)
for retrieval and [FONCTIONNEMENT.md](FONCTIONNEMENT.md) for request flow.
