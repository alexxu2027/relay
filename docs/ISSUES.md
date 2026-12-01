# Open issues

Running list of blockers, unverified claims and decisions still to make. Newest first within each section. Close an item by moving it to "Resolved" with the date and how.

## Unverified (needs a live test or source check)

- **U1. Personal-plan connector support.** The spec says Claude personal plans support remote MCP custom connectors, and that ChatGPT full MCP is for Business, Enterprise and Edu, read-only on Pro, with Plus not established. This comes from the planning package's reading of provider help pages on 2026-11-30. It has not been re-checked or tested here. Step 1 tests it.
- **U2. Tool use without prompting.** Unknown how often a chat AI calls Relay without being told to. Measured in checklist Part B, prompt 8.
- **U3. Origin and Host headers from AI hosts.** The test server rejects unknown Host headers and unknown Origin headers (DNS-rebinding protection). If a host sends an Origin other than `https://claude.ai` or `https://chatgpt.com`, connection may fail. If so, record the header and adjust `allowed_origins`.
- **U4. OAuth compatibility (spec G0-03).** The test server has no login (ADR 0013). The real connector needs OAuth, and which implementation works with each host is still untested.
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
