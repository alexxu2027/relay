# 0012. Model-agnostic core

**Status:** Accepted, 2026-11-30, by the owner

**Context.** Both pilot users use Claude. The product must work with any AI assistant.

**Decision.**
- The core (storage, change tracking, project log) never depends on one AI provider. Change tracking is deterministic code.
- AIs connect through MCP, an open standard, or through a copy-paste brief.
- Provider-specific conveniences, such as instruction files for one assistant, are optional extras and never the only route.
- Each connector step is also tried with a second assistant on a free plan, and the result is recorded in `docs/ISSUES.md`.

**Revisit if** a needed capability exists only in one provider's proprietary interface. Record it as a new ADR.
