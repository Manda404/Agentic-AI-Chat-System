# Step-by-step operation

## Autonomous strategy (default)

1. The router answers greetings, arithmetic, inventory and general questions directly.
2. For a research question, the agent restates the goal and lists what is missing.
3. It chooses one action: search documents, search the web, read, compare, ask the user, write or stop.
4. The server checks the action, runs it and returns the result. Steps 3 and 4 repeat.
5. The writer answers from the selected passages, with citations.
6. The verifier approves, asks for a correction, or sends the agent back to research.
7. Local citation and secret checks run before publication.

Limits are described in [ARCHITECTURE_AGENT.md](ARCHITECTURE_AGENT.md).
Diagnostics are in evaluation.autonomous_agent, calls_by_role and collaboration.

## Team strategy

1. The lead splits the question into one to three sub-questions and picks a source for each.
2. One researcher per sub-question works in parallel, with the autonomous actions above.
3. With several parts, the judge checks the evidence of each one. It can send the researchers concerned back once.
4. The writer answers and names the parts that are not proven.
5. The evaluator checks every sentence. It accepts, asks for one correction, or asks for more evidence.
6. Sentences that are still unsupported are removed, or the answer is withheld.
7. Local citation and secret checks run before publication.

Diagnostics are in evaluation.team, answer_review, calls_by_role and collaboration.

## Observability page

Open `/observability` from the chat header. It shows the path of each question through the agents,
durations over time, tokens by agent, answer checks and the latest results over 1, 7 or 30 days.
It updates every 15 seconds while the tab is visible; Auto-refresh can be switched off.

- **Access:** administrators only, except with `APP_ENV` set to development, local or test. Grant the role with `python -m app.grant_admin`.
- **Stored data:** timings, token counts, source mode and outcomes. Never questions, answers, document names or users.
- **Storage:** `traces.sqlite3`, next to the daily call counter, kept for 30 days. Without a persistent disk it is lost on redeploy.
- **Not measured:** token usage when the provider does not report it, embeddings, and answer relevance.

## Specialist strategy

1. Startup builds services without an LLM probe. Set CHAT_STRATEGY=specialist.
2. Uploads extract and index document fragments; embeddings may use HF. Access depends on
   the document scope: shared by default locally, per owner in production
   (see [RAG_SYSTEM.md](RAG_SYSTEM.md#who-can-see-a-document)).
3. The router handles greetings, arithmetic, inventory and general answers directly.
4. Research requests honor documents/web/mixed modes. Auto uses conservative local
   routing or optional LLM planning. Explicit modes bypass paid planning.
5. Only selected researchers run. Document research uses authorized search/read/compare;
   web research uses Tavily. Each can reformulate or select discovered evidence in
   at most two decisions. Neither generates an answer or sees the other's excerpts.
6. Each source is reduced around the question and the search queries. The bounded,
   interleaved evidence bundle is handed to WriterAgent. It produces
   the only final answer, with citations and explicit missing-source instructions.
7. Optional EvidenceVerificationAgent reviews the answer and evidence. One writing
   correction is allowed only when rewrite and re-review fit in the hard budget.
   A missing-evidence verdict abstains instead of starting unlimited research.
8. Local citation, publication and secret checks always run before final output.
   Citation rejection reports missing, invalid or lexically unsupported references,
   rather than asking for a document after a successful web search. No retry is added.
9. The SSE endpoint streams public stages and returns the final response. History
   is owner-scoped. Researchers' diagnostics contain evidence counts, not drafts.

If a researcher's next action is invalid after a successful search, research ends
and existing evidence reaches the writer. The researcher's diagnostic records
`invalid_agent_action` with `handoff_existing_evidence`; it does not add a retry.
With no collected evidence, the response still abstains. Access failures remain blocking.

For explicit latest/recent news requests without a year, the web researcher applies
Tavily's news topic and a one-week window (one day for today, one month if requested).
The window comes from the user's question and survives model query reformulation.
General and historical questions retain unfiltered search. Returned publication dates
are included in evidence; filters alone do not prove that each reported event is recent.

Default limits: 6 LLM calls total; 2 decisions per researcher; 90-second global
research timeout. Optional LLM planner/reviewer are disabled; enable through
AGENT_LLM_PLANNING / AGENT_LLM_VERIFICATION. Research reserves the writer's call.
The daily HF cap also counts embedding batches; it does not cover Tavily.

Diagnostics: evaluation.calls_by_role, source_status, specialist_workflow,
collaboration, tool_results and evaluation.answer. The baseline comparison
mode remains available; see [ARCHITECTURE_AGENT.md](ARCHITECTURE_AGENT.md).
