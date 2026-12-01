# Open issues

Running list of blockers, unverified claims and decisions still to make. Newest first within each section. Close an item by moving it to "Resolved" with the date and how.

## Unverified (needs a live test or source check)

- **U1. Personal-plan connector support. Documentation re-checked 2026-11-30; live test still pending.**
  - Claude support article 11175166 says custom connectors using remote MCP are available on Free, Pro, Max, Ultra, Team and Enterprise plans. Free users are limited to one custom connector.
  - Claude: no plan-based read/write limit is stated. Auth options are OAuth ("Use Claude's published identity", "Register automatically", or "Use your own OAuth client" with redirect `https://claude.ai/api/mcp/auth_callback`) or "No sign in" with fixed request headers. The server must be public on HTTPS port 443. Claude connects from Anthropic's cloud for every client.
  - OpenAI article 12584461 says full MCP is for Business and Enterprise/Edu, on web only. Pro can connect with read/fetch only. Free and Plus are not mentioned, so assume they are unsupported until tested.
  - Consequence: the second-AI check (U5) on a free ChatGPT account will likely fail. Record the actual result.
- **U2. Tool use without prompting.** Unknown how often a chat AI calls Relay without being told to. Measured in checklist Part B, prompt 8.
- **U3. Origin and Host headers from AI hosts.** The test server rejects unknown Host headers and unknown Origin headers (DNS-rebinding protection). If a host sends an Origin other than `https://claude.ai` or `https://chatgpt.com`, connection may fail. If so, record the header and adjust `allowed_origins`.
- **U4. OAuth compatibility (spec G0-03).** The test server has no login (ADR 0013). The real connector needs OAuth, and which implementation works with each host is still untested.
- **U6. Real connector with a header token (C4).** The app's `/mcp` connector accepts project-scoped access tokens as `Authorization: Bearer`. It is tested with the MCP SDK client. Claude's "No sign in" plus request-header option is documented but not yet tried live. Next live session: run the real app through the tunnel and add the connector with the header.
- **U5. Second AI.** Whether any free-plan non-Claude assistant accepts a custom MCP connector. Checklist Part D.

## Decisions for the owner

- **D1. License.** The repo is public with no license, which means "view only, no reuse rights." Choose one (e.g. MIT, Apache 2.0, or a source-available license) or keep none. This matters if Relay becomes a company.
- **D2. Hosting for milestone 1.** Needed before step 4 so the cloud chat app can reach Relay when no laptop is on. Must be a free tier unless approved.
- **D3. Login approach for step 2.** Proposed: a simple built-in login for the pilot, with the real identity and OAuth choice made after step 1 results.

## Known limits (accepted)

- **L1.** The tunnel URL changes every session, so testers re-add the connector each time.
- **L2.** Test-server notes are held in memory and lost when the server stops (by design).
- **L3.** Windows ARM64 (spec target) is not tested on this x64 machine. The laptop is ARM64.

## Resolved

(none yet)
