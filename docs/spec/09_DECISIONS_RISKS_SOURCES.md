# Decision log, risks and research references
## Architecture decision records (proposed)
| ADR | Decision | Rationale / revisit trigger |
|---|---|---|
| 001 | Existing native personal AI plans first | user requirement; revisit only with explicit approval |
| 002 | Official MCP + manual fallback, no scraping | provider constraints; reconsider only written authorization |
| 003 | Dashboard before custom chat | focus on state, reduce model expense |
| 004 | Postgres authoritative, object storage originals | transactionality, low overhead; graph DB only if profiling shows need |
| 005 | Material changes reviewed | prevents speculative contamination; automate only proven low-risk cases |
| 006 | Capture local-only preview experiment | protect privacy; native app after incremental value |
| 007 | Railway/Supabase/R2 proposed | managed cost and speed; review regional/data needs |
| 008 | Finance-shaped pilot not finance-only architecture | realistic test, broad applicability |
| 009 | No customer data training by default | privacy and licensing; explicit separate rights required |

## Risk register
| Risk | Severity | Mitigation / owner |
|---|---|---|
| ChatGPT Plus connector not available | Critical | G0 live test, published plugin approval, manual fallback; integration lead |
| Host does not consistently retrieve/publish | High | explicit invocation, receipts, fallback, measure adoption; product |
| Screen capture violates provider terms | Critical | exclude AI interfaces unless authorized; legal review; founder |
| Sensitive content escapes | Critical | preview, source boundaries, fail closed, ACL tests; security |
| False semantic conflicts | High | exact checks, review, benchmark; ML/backend |
| File cache/formula inaccuracies | High | mark unknown, no silent recalc; artifact lead |
| Users refuse workflow friction | High | concierge pilot, measure repeat use; product |
| Costs exceed price | High | metering, quotas, stress tests; founder |
| Competitors already solve core pain | High | same-task live benchmark; product |
| Desktop signing/platform complexity | Medium | browser experiment first; client lead |

## Open questions before commitment
Actual founder availability and budget; name/domain/trademark; first pilot recruitment; whether personal ChatGPT Plus published-plugin route permits required actions; partner eligibility; exact OAuth implementation; desired default sharing policy; capture consent and local OCR benchmarks; file type/size limits; retention policy and legal obligations; willingness to pay per seat vs project. Decisions must be documented, not silently assumed.

## Primary research links (reviewed 2026-11-30 unless noted)
- OpenAI custom MCP availability and permissions: https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt (full MCP Business/Enterprise/Edu; Pro read/fetch; Plus custom support not established).
- OpenAI Apps SDK: https://help.openai.com/en/articles/12515353-building-with-the-apps-sdk
- OpenAI subscription usage: https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites
- OpenAI partner client ID: https://developers.openai.com/siwc/request-client-id
- OpenAI open-source/local integration distinction: https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt
- OpenAI consumer terms: https://openai.com/policies/terms-of-use/ (automated extraction restriction).
- Claude remote MCP: https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp
- Claude authentication restrictions: https://code.claude.com/docs/en/legal-and-compliance
- Anthropic consumer terms: https://www.anthropic.com/legal/consumer-terms (review applicable version before launch).
- Browser screen capture: https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getDisplayMedia (explicit permission each session).
- Supabase pricing: https://supabase.com/pricing
- Railway pricing: https://railway.com/pricing
- R2 pricing: https://developers.cloudflare.com/r2/pricing/

## Implementation reference links to verify during spikes
MCP specification https://modelcontextprotocol.io/specification/ ; Supabase queues https://supabase.com/docs/guides/queues ; Tauri https://v2.tauri.app/ ; Windows capture https://learn.microsoft.com/en-us/windows/uwp/audio-video-camera/screen-capture ; Apple https://developer.apple.com/documentation/screencapturekit ; Screenpipe https://github.com/screenpipe/screenpipe (license review mandatory); Google Drive https://developers.google.com/workspace/drive/api/guides/about-changes ; Microsoft Graph https://learn.microsoft.com/en-us/graph/delta-query-overview .

No provider partnership, code implementation, live integration test, customer validation, legal review or competitor hands-on test has been completed in this package. Pricing and schedules are planning estimates. Recheck current provider terms and plan entitlements before implementation. This document supersedes earlier assumptions about unrestricted personal-plan custom MCP or embedded inference.
