# ADR 0027: Where a document's numbers come from

Date: 2026-12-22. Status: accepted.

**Problem.** The change check finds old numbers after a model changes. It can't answer "where does this number come from?" for any number in a deck.

**Decision.**
- Each number in a document's current version is matched to cells in the project's current models by value, unit, year and nearby words. No AI, so the answer is the same every time.
- When several cells fit, all are listed and the number says "check this one". Relay never picks silently.
- A signed-in person can confirm the cell, or say the number isn't from a model. That is remembered by the words around the number, so it survives a new value or a new place, but not new wording. AI connections can only read.
- Numbers in pictures are only checked once somebody's AI has read them (ADR 0033, 2026-12-24); other unread parts are named on the page. Since 2026-12-22 PowerPoint charts are read like a table (categories by series), and in Word also headers, footers, notes and text boxes. Scatter charts, lines with more than 40 points and charts in Word are still only named as not read.
- Parsed files are kept in memory for a while. Saved versions never change, so this can't go stale.

**Limits.** A match can be a coincidence. If a confirmed cell's row label changes or the cell moves, Relay asks again. Small whole numbers without a unit are left out.
