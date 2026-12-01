# 0001. Spec baseline

**Status:** Accepted, 2026-11-30

The planning package proposed nine decisions. They are adopted as the baseline:

1. Users keep their existing personal AI plans and native apps. Revisit only with the owner's explicit approval.
2. Connect through official MCP connectors, with a manual copy-paste fallback. No scraping. Reconsider only with written authorization from a provider.
3. Build a dashboard, not a custom chat app.
4. PostgreSQL is the source of truth, and original files go in object storage. Add a graph database only if profiling shows a need.
5. A person reviews every material change. Automate only cases proven low-risk.
6. Screen capture is a local-only, preview-first experiment. Build a native app only after it shows value.
7. Railway, Supabase and R2 were proposed for hosting. **Not adopted yet:** Railway has no lasting free tier, which conflicts with the no-paid-dependencies rule. Hosting is chosen later with the owner's approval.
8. A finance-shaped pilot, without a finance-only architecture.
9. No training on customer data by default.
