# Relay scorecard: the yardstick for "make it better" runs

Written 2026-12-10. Alex approved the plan and the build in one go.

The headline goal: **a person can do the whole loop without leaving their AI chat.** The Relay
page is a place to glance at, not a place you have to go.

"Better" is only real if it can be measured, so each goal below has a score the computer works
out itself, from scripted runs against the real app and real database. My opinion is never part
of a score. Answer keys (what a good result looks like) are written down in the test files, and
Alex can edit them.

## The goals and their scores

| # | Goal (Alex's words) | Score names | What a score means | Target |
|---|---|---|---|---|
| 1 | Fewer tab switches and clicks | `w1_trips_out_of_chat`, `w1_page_clicks`, `w2_steps` | In the scripted loops, how often a person has to go to the Relay page, and how many clicks they make there. `w2_steps` counts every action in the "two at once" loop. | 0 trips out of chat for the common loops |
| 2 | No dual inputs (giving Relay the same information twice) | `w1_told_twice` | Times a person tells Relay something it already has, for example ticking "fixed" on a place that the saved deck already shows as fixed, or typing a reason that was already given. | 0 |
| 3 | No unchecked overwriting when two people work at once | `races_lost`, `races_unclear` | Race scenarios: two people or AIs act on the same thing from the same starting point. `races_lost`: someone's work silently lost or silently overruled. `races_unclear`: the second person isn't told who changed what. | 0 and 0 |
| 4 | Plain words for people, detail for the AI (a balance, not zero jargon) | `page_jargon`, `page_long_sentences`, `plain_message_gaps` | Words people never need on the page (internal ids, code names, raw data). Technical words that help (v2, slide 2 speaker notes, Assumptions!C5) are allowed. Sentences over 30 words. AI write tools with no short message the AI can pass on to the person. | 0, few, 0 |
| 6 | Clear catch-up messages and next steps | `catchup_missing`, `brief_chars_over_cap` | Scripted situations with answer keys: from one Relay call, does the AI learn what changed, who changed it, why, what is out of date, what waits on you, and a next step? Counts the facts it misses. Plus how far the briefing runs over 8,000 characters (about two pages) on a big project, so it stays readable. | 0 and 0 |
| 7 | Finding out-of-date numbers | `detect_missed`, `detect_false_alarms`, `detect_downgraded` | A set of small cases with planted old numbers ($420m, $420 million, $0.42bn, 15x, a FY2028 trap...). Missed: an old number not flagged. False alarm: a fine number flagged. Downgraded: a clear case only marked "check". | 0, 0, 0 |

Goal 5 (works with any AI) is shelved for now, at Alex's request.

Guardrail, not a score: every normal test and the scorecard tests pass after every change.

## How the scores are checked

- Scorecard tests live in `apps/api/tests/scorecard/`. They run with the normal tests (and in CI).
- `docs/scorecard/baseline.json` holds the best scores so far. **A test fails if any score gets
  worse than the baseline**, so a change that helps one goal can't quietly hurt another.
- Each run writes the scores to `var/scorecard/latest.json` (not committed). The plumbing is in `scoring.py`, the people and page helpers in `harness.py`.
- `uv run python scripts/scorecard.py` runs the scorecard and prints a table: score, best so
  far, target. `--save` makes the new scores the baseline and adds a dated line to `log.md`.

## The scripted loops

- **W1, catch up and fix:** Bob's AI saves a new model with a reason. Alice's AI catches up,
  fixes the deck and the write-up, and saves them. Then whatever is still left (ticking the
  out-of-date checklist, agreeing with Bob's save) is done the cheapest way the product allows:
  in chat if a tool exists for it, otherwise on the page. The end state is fixed and checked:
  nothing left out of date, Bob's save agreed, no open checklist.
- **W2, two at once:** Alice's AI and Bob's AI open the same model and both edit it. Bob saves
  first. Alice's save must be refused, she must learn what Bob changed, and the final model must
  hold both changes.

The scripts use the cheapest path that exists. When a round adds a chat tool, the script is
updated to use it, but the end-state checks never get weaker.

## How a "make it better" run works

1. Run the scorecard. Pick the goal furthest from its target (goals 1 to 3 weigh most).
2. Make one focused change.
3. Re-run everything. Keep the change only if its score improves and nothing else gets worse.
4. `--save` the new baseline, update HANDOFF.md, commit and push.
5. Repeat, up to 5 rounds per run.

Stop and ask Alex instead when the next change:
- costs money, calls a paid AI service, or touches hosting or accounts;
- deletes data, or reverses one of his decisions;
- is mainly about the look of the page (parked for later).

Every 2 or 3 rounds, check in with Alex: the scores measure proxies, and his and Nacho's sense
of what feels clear is the final word.
