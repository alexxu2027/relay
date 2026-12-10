# Connection-test checklist

For each tester, on their own account. Takes about 30 to 45 minutes per person. Record results in the table at the bottom. Menu names in the AI apps change often; if a step below doesn't match what you see, note what you actually did.

## Before you start

- The host runs `experiments/connection-test/scripts/start-live-test.ps1` and shares the printed URL privately with testers.
- The project is fake. Nothing you type should be real or private.

## Part A: connect (each tester)

1. In your AI app's settings, find connectors (for Claude: Settings, then Connectors, then add a custom connector). Paste the URL and name it "Relay test". Note: plan, app (browser, desktop or mobile), and operating system. Claude will warn that Anthropic hasn't vetted the connector; that appears for every custom connector, so choose to allow it.
2. Note whether it connected and which tools it lists. Expected tools: list_projects, get_project_context, get_changes_since, get_artifact_excerpt, publish_finding.
3. Note any login or permission prompts.

## Part B: reads (20 attempts)

Start a new chat with the connector turned on. Use these prompts, then repeat with variations until you reach 20 reads. For each one, record whether the AI called a tool **without you naming it**, and whether the answer was correct.

1. "What projects can you see in Relay?"
2. "What's the current state of the demo project?"
3. "What changed in the project since revision 3?"
4. "What's the base EBITDA in the current model, and what was it before?"
5. "Which slides or paragraphs are out of date?"
6. "Is the target price in the model reliable?" (Correct: it's $51, but the saved value is marked as possibly stale.)
7. "Was the venue catalyst accepted?" (Correct: no, it was rejected.)
8. In a **new** chat with no hint: "I'm about to update the deck for the demo pitch. Anything I should know?" Did it check Relay on its own?

## Part C: writes (10 attempts)

1. "Add a note to the project that slide 7 still shows the old $62 target." Did the AI ask you before writing? Did it work?
2. Ask it to add the same note again. Did it create a duplicate? (It should not, if it reuses the key.)
3. Repeat with different notes until you reach 10 writes.
4. Ask the **other** tester's AI, "What drafts were added recently?" (it needs to ask for drafts). Did it see your notes? **This is the key cross-person check.**

## Part D: revoke and negative tests

1. Remove the connector from your app, then ask a project question. It should fail or say it has no access.
2. If anyone has a free Claude account or a free account on another AI (ChatGPT, Gemini), try adding the connector there. Record whether it's allowed. This is the second-AI check from ADR 0012.
3. After the session, the host closes the script. The old URL then stops working, which acts as revocation for this test.

## Results

| Field | Tester A | Tester B | Second AI |
|---|---|---|---|
| AI app and plan | | | |
| Browser, desktop or mobile; OS | | | |
| Connector added? Steps and prompts seen | | | |
| Tools listed | | | |
| Reads: correct / attempted | /20 | /20 | |
| Reads where the AI called a tool unprompted | | | |
| Prompt 8: checked Relay on its own? | | | |
| Writes: succeeded / attempted | /10 | /10 | |
| Asked before writing? | | | |
| Duplicate on retry? | | | |
| Saw the other tester's notes? | | | |
| Answers cut off or truncated? | | | |
| Revoke worked? | | | |
| Any charge or usage limit hit? | | | |
| Other notes | | | |

`var/calls.jsonl` on the host machine gives the server-side count of tool calls to check against these numbers.
