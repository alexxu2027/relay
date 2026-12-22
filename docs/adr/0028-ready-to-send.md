# ADR 0028: The "ready to send" check

Date: 2026-12-22. Status: accepted.

**Problem.** Before a deck goes out, someone has to remember to look for old numbers, unagreed model changes and open questions.

**Decision.**
- A button on each deck or write-up runs one check. **Not ready** means it quotes a number the model has replaced, or a model its numbers come from has a change no teammate agreed with. That includes changes people saved themselves, so the result has its own Agree button.
- Everything else is "worth a look": numbers with no clear source, open questions, someone editing, parts Relay can't read.
- With only one editor in the project, nobody could agree, so that becomes "worth a look".
- The result names the exact versions checked. It is marked out of date when a file, agreement, question, confirmed number or the team changes.
- It never blocks a download, and nothing can be waved through. An AI can run the check (`check_ready_to_send`); its run isn't saved to the page.

**Limits.** "Nothing stands in the way" only covers what the check looks at. It can't judge the argument.
