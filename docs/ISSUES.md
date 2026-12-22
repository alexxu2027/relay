# Open issues

Running list of blockers, unverified claims and decisions still to make. Newest first within each section. Close an item by moving it to "Resolved" with the date and how.

## Unverified (needs a live test or source check)

- **U1. Personal-plan connector support. Documentation re-checked 2026-11-30. Claude on the web passed live on 2026-12-10 (owner's own account); Nacho's account, the desktop and mobile apps, and ChatGPT still untested.**
  - Claude support article 11175166 says custom connectors using remote MCP are available on Free, Pro, Max, Ultra, Team and Enterprise plans. Free users are limited to one custom connector.
  - Claude: no plan-based read/write limit is stated. Auth options are OAuth ("Use Claude's published identity", "Register automatically", or "Use your own OAuth client" with redirect `https://claude.ai/api/mcp/auth_callback`) or "No sign in" with fixed request headers. The server must be public on HTTPS port 443. Claude connects from Anthropic's cloud for every client.
  - OpenAI article 12584461 says full MCP is for Business and Enterprise/Edu, on web only. Pro can connect with read/fetch only. Free and Plus are not mentioned, so assume they are unsupported until tested.
  - Re-checked 2026-12-22: the same article names only Business and Enterprise/Edu, and no longer mentions Pro. Relay's side was built to OpenAI's documentation that day (ADR 0031) but not tried with a real account: follow `docs/chatgpt-test.md`.
  - Consequence: the second-AI check (U5) on a free ChatGPT account will likely fail. Record the actual result.
- **U2. Tool use without prompting.** Unknown how often a chat AI calls Relay without being told to. Measured in checklist Part B, prompt 8.
- **U3. Origin and Host headers from AI hosts.** The test server rejects unknown Host headers and unknown Origin headers (DNS-rebinding protection). If a host sends an Origin other than `https://claude.ai` or `https://chatgpt.com`, connection may fail. If so, record the header and adjust `allowed_origins`.
- **U4. OAuth compatibility (spec G0-03). Built in C6; host compatibility untested.** `/mcp` now supports the full flow, implemented with the MCP SDK's provider interface: discovery, dynamic client registration, PKCE, a consent page that picks one project, 1-hour access tokens, rotating 30-day refresh tokens, and revocation. 11 tests drive it the way a host would. **Live result 2026-12-10: works with Claude on the web.** Adding the custom connector with only the URL, then Connect, ran discovery, registered automatically (`POST /register` 201), opened our consent page, and exchanged the code for a token (`POST /token` 200) with no errors. Claude shows its standard "Anthropic hasn't vetted this connector" warning first; that is expected for any custom connector. Not yet tried: refresh after the 1-hour token expires in a real session, and revoke from Claude's side.
- **U6. Real connector with a header token (C4).** Tool use itself passed live on 2026-12-10 (through OAuth): Claude read the project, explained model v2's change and the stale deck and write-up places, correctly treated slides 5 and 6 as needing a person, and published an accurate draft finding that the owner accepted. Only the header-token path is still untested. The app's `/mcp` connector accepts project-scoped access tokens as `Authorization: Bearer`. It is tested with the MCP SDK client. Claude's "No sign in" plus request-header option is documented but not yet tried live. Next live session: run the real app through the tunnel and add the connector with the header.
- **U5. Second AI.** Whether any free-plan non-Claude assistant accepts a custom MCP connector. Checklist Part D.

- **U9. First connector request after connecting is refused with 400.** Seen in every new Claude session on 2026-12-10: one `POST /mcp` 400, then the retry succeeds within a second. Harmless so far. The SDK's 400 body isn't logged, so the cause is unconfirmed; likely a session id from an earlier connection. Next live run: log the 400 response body (not headers) to confirm.

## Decisions for the owner

- **D2. Hosting for milestone 1.** Needed before step 4 so the cloud chat app can reach Relay when no laptop is on. Must be a free tier unless approved. Decided 2026-12-11 for development: option A (desktop plus a stable free tunnel, Tailscale Funnel suggested). Chosen 2026-12-21: Tailscale Funnel, free plan. Set up and running in public mode the same day; it is reachable only while the desktop and `scripts/start-relay.ps1` are on.
- **D3. Login approach for step 2.** Proposed: a simple built-in login for the pilot, with the real identity and OAuth choice made after step 1 results.
- **D4. Can people accept their own AI's drafts?** Decided 2026-12-11: yes. Since step 2 the code only lets a teammate agree with an AI save; built the same day: you can Confirm your own AI's save. It shows as "you confirmed your AI's save", still waits for a teammate, and doesn't set aside anyone's drafts; a version you uploaded yourself still needs a teammate.
- **D5. Agree with a teammate's save from chat?** Raised 2026-12-11 by the scorecard: the last page trip in the main loop is the Agree click. The PRD (spec 03) says "Only human UI reviewer can accept authoritative material changes in MVP", so the AI can't agree for you. Options: keep it (one trip to the page per teammate save), or allow "agree" from chat when you say so in the chat, shown as "agreed by Alex through their AI". Decided 2026-12-11: allow it. Built the same day as the `agree_with_save` tool: only after the person says so in chat, needs a write connection, and is always shown as "through their AI". This relaxes the PRD rule above for the MVP.

## Security work still open (2026-12-21)

- **S9.** The file reader (ADR 0030) runs under the same Windows account as Relay. Use a separate account or a container before hosting for strangers.
- **S10.** Authenticator secrets are not encrypted in the database or in backups (ADR 0029).
- **S8.** Pillow 13.0.0 has a published crash bug with no fixed version yet (GHSA-rr9w-vmjp-9cg9, 2026-12-22). Relay never uses the affected part (ImageMath), so `.github/workflows/dependencies.yml` ignores that one notice. Upgrade and remove the exception when a fix is out.
- **S1.** Password reset and email checks are built but email is off: no mail service has been chosen. Until then the operator makes reset links (`relay-admin reset-link`). Not tried with a real mail service.
- **S5.** The injection guard has not been tried against a real AI.
- **S6.** `RELAY_SIGNUP` defaults to `open`. `scripts/start-relay.ps1` sets `invite`; `scripts/start-app-tunnel.ps1` (temporary tunnel, test data only) does not.
- **S7.** Daily backups are on the same disk as Relay and are not encrypted.

## Known limits (accepted)

- **L1.** The tunnel URL changes every session, so testers re-add the connector each time.
- **L2.** Test-server notes are held in memory and lost when the server stops (by design).
- **L4.** The failed-login lock is per email, so anyone can lock a known email out for 15 minutes by failing 5 times. This is the usual trade-off; the alternative (per address) lets a spread-out attacker guess forever. Revisit with a managed identity provider or emailed unlock links.
- **L5.** Rate-limit counters are kept in memory: they are per process and reset on restart. Fine for one server; several servers need a shared store.
- **L6.** A project whose last project-level owner leaves its workspace is still managed by the workspace's owners and admins, but has no project-level owner until one is added. Harmless; shown on the project page.
- **L7.** The project page's "add from the workspace" list is only offered to owners who are in the workspace. Guest owners (joined by invite link) use invite links instead; the API refuses them the same way for anyone, so it can't be used to find out who is in the workspace.
- **L8.** If the app crashes on a request, uvicorn also prints the Python traceback to its own console. Tracebacks don't include variable values, and SQL errors hide their parameters, but the console output should still be treated as private.
- **L3.** Windows ARM64 (spec target) is not tested on this x64 machine. The laptop is ARM64.

## Resolved

- **S2. Two-step sign-in.** Resolved 2026-12-22 (ADR 0029).
- **S4. Files parsed inside the app.** Resolved 2026-12-22 (ADR 0030); what is left is S9.
- **S3. Vulnerable dependencies.** Resolved 2026-12-22: `.github/workflows/dependencies.yml` checks both lock files on every push and every Monday.
- **U7. SDK revocation quirk.** Resolved 2026-12-06. The MCP SDK (1.30.0 installed; 2.3.0 and upstream main still the same, no upstream issue filed) makes `client_secret` required on `/revoke`. `mcp_server._allow_revoke_without_secret` swaps in a model where it defaults to empty, so public clients can revoke without it. Regression test: `test_revoke_works_without_client_secret`.
- **D1. License.** Resolved 2026-12-06: the owner chose MIT for now (`LICENSE`).
- **U8. Housekeeping.** Resolved 2026-12-02 by S2: `relay_api/maintenance.py`, run every hour by the app or by `relay-admin cleanup`.
