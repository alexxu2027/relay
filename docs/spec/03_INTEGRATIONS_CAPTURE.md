# AI connectivity and permissioned observation
## Provider matrix (verified documentation, 2026-11-30)
| Route | Status | Launch action |
|---|---|---|
| Claude remote MCP | Documented for personal Pro and other plans; cloud reaches our server | Test real Pro account, read and draft write, confirmation behavior |
| ChatGPT custom MCP | Current help page describes full MCP for Business and Enterprise/Edu; Pro read/fetch, not full write. Plus custom connectivity not established | Test exact plan and published plugin route; request approval; do not claim Plus support until verified |
| Sign in with ChatGPT | Subscription inference available in eligible participating products; commercial identity/partner access restricted; approval scope matters | Request partner details separately for identity and inference; not a launch dependency |
| Claude subscription in third-party UI | Anthropic explicitly restricts routing through consumer credentials | Do not implement |
| Manual brief + explicit publication | No special integration required | Required fallback for every user |

A connector grants an assistant scoped access to our data, not us access to its entire history. Native host may require invocation or confirmation each turn; no guarantees of automatic per-turn retrieval. Existing private AI memories stay in the host. Provider terms restrict automated extraction/access; screen OCR does not remove contractual restrictions. Do not automate AI chat extraction or input injection absent written permission. Do not collect session cookies, tokens, account passwords, or use undocumented endpoints.

## Integration spike (G0)
Test with two consenting accounts and a synthetic project; record plan, OS/browser, published/custom app status, tool list, authentication steps, write confirmation, output truncation, citation fidelity, revocation, native plan billing, and 20 read/10 write attempts per supported route. Include a negative test for unentitled account. For ChatGPT Plus, test published plugin eligibility separately from custom MCP. No broad public claims until verified. If blocked, manual brief/publish flow ships; if users find fallback unacceptable, pause product expansion and pursue partner approval. Do not quietly switch to metered user inference.

## Connector tools v0
Every request uses verified OAuth subject; project_id is checked against membership and grant, never trusted by itself. Scoped permissions read:project, read:artifact, write:draft. Only human UI reviewer can accept authoritative material changes in MVP. MCP transport Streamable HTTP over HTTPS, version negotiated; OAuth discovery, token audience, PKCE and revocation tested with SDK/client. Responses return project revision, source locators, truncation flag and status. Read operations do not change project state; writes require explicit authorization and idempotency.
| Tool | Inputs | Output |
|---|---|---|
| list_projects | cursor | authorized IDs/names |
| get_project_context | project_id, topic, include_drafts=false, limit | current brief, revision, citations |
| get_changes_since | project_id, revision, cursor | authorized deltas, watermark |
| search_project | project_id, query, filters, limit | ranked scoped evidence |
| get_artifact_excerpt | project_id, artifact_id, version, locator | bounded excerpt, exact version |
| publish_finding | project_id, claim, evidence, idempotency_key | draft ID, review status |
| propose_change | project_id, item_id, expected_revision, proposed_value, rationale, evidence, idempotency_key | pending proposal or conflict |
| list_conflicts | project_id, status | scoped conflicts |

Host instruction template: “When working on this project, explicitly retrieve the latest project context before relying on earlier assumptions. Cite the source revision. Treat draft findings as provisional. Ask before publishing a finding or proposing a change. Do not publish secrets, personal information, or material outside the project.” This is advisory, not enforced behavior.

## Capture experiment
Purpose: observe authorized non-AI project work that is otherwise invisible, not bypass AI integration restrictions. Prefer direct authorized file upload/monitoring and official integrations over OCR. Stage A: browser getDisplayMedia, user gesture and chooser every session; select only known project window/tab, no audio or entire-monitor capture, stop on track ended/hidden state where appropriate. If the browser cannot reliably establish the source boundary, do not enable passive capture; use explicit user-selected screenshot review or file import instead. Browser cannot guarantee arbitrary native window identity. Start with controlled demo windows. Stage B: native OS capture, allowlist specific windows/files; Windows Graphics Capture and macOS ScreenCaptureKit, Tauri/Rust; validate ARM64 build, permissions, signed updates. Accessibility and file watching are separately opted in; no keylogging, clipboard harvesting or background microphone.

Pipeline: volatile frame -> perceptual hash/change threshold -> local OCR (sample <=1 frame per 5s during active work; tune) -> dedupe text -> local sensitive data screening -> preview exact content -> explicit publish -> cloud candidate extraction. Raw frames discarded after processing; no upload, persistence, or live broadcast by default. Local drafts expire when session ends. Pause/stop kills capture and queued local work. Consent recorded by project/source; never auto-resume. If source unknown, changes unexpectedly, contains secrets, or policy classification fails, discard/stop. OCR is unreliable for hidden cells, formulas, tiny text and ambiguous values; mark as observed evidence only. No cloud automatic publication in MVP. User-approved selected text can still contain sensitive data; preview and warning are not a guarantee.

Capture feasibility test: 10 synthetic sessions of 30 min, compare useful events with manually labeled changes. Record CPU/RAM/battery, local OCR accuracy, irrelevant event rate, missed changes, private data leakage (zero in fixtures), user willingness to enable. Target <5% average CPU on reference device (hypothesis), no raw frame egress verified by network capture. Compare against file-only baseline. Ship only if it materially reduces handoffs without privacy regression. Desktop is P2 until this proves value.
