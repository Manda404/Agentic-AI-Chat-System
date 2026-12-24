# Step-by-step specialist workflow

1. Startup builds services without an LLM probe. The default strategy is specialist.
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
