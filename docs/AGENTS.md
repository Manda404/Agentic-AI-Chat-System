# Agents and technical components

Current runtime: CHAT_STRATEGY=autonomous. See [ARCHITECTURE_AGENT.md](ARCHITECTURE_AGENT.md)
for contracts and [../README.md](../README.md) for settings.

- AutonomousAgent: chooses each step of the autonomous loop; never writes the answer.

Used by the team strategy, with one Researcher (the autonomous loop) per sub-question and the writer:

- ResearchLeadAgent: splits the question, chooses the source of each part, or asks for a clarification.
- EvidenceJudgeAgent: decides whether each part is proven, incomplete or contradictory.
- AnswerEvaluatorAgent: checks every sentence of the answer; never rewrites it.

Used by the specialist strategy (the writer and verifier serve both):

- SourcePlanningAgent: explicit/local source routing, optional LLM planning.
- DocumentaryResearchAgent: document evidence only, with search/read/compare tools.
- WebResearchAgent: public evidence only, through Tavily; no documentary tools.
- WriterAgent: sole final-answer generator, consumes evidence and writes citations.
  Receives structured evidence and an explicit allowlist of numeric citations.
  Researcher and writer prompts include the current UTC date. The writer locally
  normalizes `[n2, n4]` to `[2][4]` before ordinary citation validation.
- EvidenceVerificationAgent: semantic review, optional in specialist and always on in autonomous; never rewrites the answer.

EvidenceResearchAgent shares the bounded tool-loop implementation; it is not an
additional role. EvidencePreparation, retrieval, citation validation, redaction,
routing and budgeting are technical components rather than autonomous agents.
RAGAgent serves only the baseline strategy, the one-generation reference.

Researchers use ResearchDecision: search/read/compare/finish with discovered IDs.
An invalid decision stops the worker: previously collected authorized evidence is
handed to the writer, with a recovery diagnostic and no model retry. Without
evidence it abstains. Tool permission failures still abort; rejected actions and
their generated text are never executed or used as evidence.
They cannot return an answer. Every specialist generation goes through AgentBudget, with
six calls per request by default, including optional stages. Each source worker
gets at most two decisions; the writer and optional reviewer have reserved calls.
Default optional LLM planning/review are off to protect free-tier credits.

All state, evidence and counters are request-local. Tool permissions are enforced
by code; web prompts never receive private snippets or prior conversation history.
Explicit web-only mode bypasses document retrieval. Mixed evidence preserves source
types and shows missing-source diagnostics. Local checks cannot prove factual truth.

## Changing the workflow

Prefer changing the responsible component to adding another node. Preserve `ChatResponse` compatibility, shared evidence selection and code-enforced budgets. Test behavior, failures, access scope, abstention and correction limits. Update this document, [FONCTIONNEMENT.md](FONCTIONNEMENT.md), [RAG_SYSTEM.md](RAG_SYSTEM.md) and [ARCHITECTURE_AGENT.md](ARCHITECTURE_AGENT.md) when the contract changes.
