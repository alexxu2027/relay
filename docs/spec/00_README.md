# Project Relay | Planning package
Version 0.1 · 2026-11-30 · Working name only, not trademark-cleared

## Start here
This is a proposed engineering and product baseline for a shared AI coworking layer. No code has been implemented. The founding use case is two collaborators on a Sphere Entertainment investment pitch, independently using ChatGPT and Claude while exchanging model, deck, writeup and reasoning updates manually.

**Non-negotiable:** users should continue using personal AI plans in their native applications wherever supported. No required API keys, duplicate inference subscription, credential interception or automated chatbot scraping. The product must deliver useful collaboration even if a host cannot invoke a connector automatically.

| Document | Purpose |
|---|---|
| 01_PRD.md | Product scope, journeys, requirements and release gates |
| 02_ARCHITECTURE.md | System design, data model, synchronization algorithms and deployment |
| architecture.svg / architecture.dot | Rendered and editable architecture map |
| 03_INTEGRATIONS_CAPTURE.md | Provider constraints, connector contract and local observation design |
| 04_ENGINEERING_HANDOFF.md | Implementation sequence, API contracts, tests and initial agent prompt |
| 05_SECURITY_PRIVACY.md | Threat model, permissions and data lifecycle |
| 06_GTM_COMPETITION.md | Competitive hypotheses, distribution, pricing and validation |
| 07_ROADMAP_BACKLOG.md | Prioritized delivery plan, owners and exit criteria |
| 08_EVALUATION.md | Reproducible Sphere benchmark and acceptance tests |
| 09_DECISIONS_RISKS_SOURCES.md | ADRs, open questions, risks and primary references |
| backlog.csv | Importable initial issue list |

Read the PRD and decisions first; do the provider feasibility spike before building the full application. Treat proposed dates, prices, architecture choices and performance targets as hypotheses. Use synthetic or explicitly authorized project materials. The founding example is not a commitment to a finance-only product.
