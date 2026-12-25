# ADR 0033: Numbers inside pictures

Date: 2026-12-24. Status: accepted, live test with Claude on the web open.

**Problem.** Charts pasted as pictures hold numbers people forget to update. Relay could only say "4 pictures not checked".

**Decision.**
- Relay still has no AI of its own. A connected AI looks at a picture (`open_picture`) and reports the printed numbers with their names (`save_picture_numbers`). Any AI app that can show a picture from a connector can do this.
- A reading belongs to the exact picture and its crop. It carries over to later versions, and a replaced picture counts as unread.
- The numbers go through the same matching as text, so the answer is the same every time once a picture is read.
- They are marked "Read from a picture by Ann's AI" and are never treated as certain: an old one says "check this one", and pictures alone never make a file "not ready".
- Readings are saved without asking the user first, because they change no file. They need a connection that may write.
- Only printed numbers count. The AI is told never to estimate from bar heights, and to say what it couldn't read; people see that note.
- After an AI saves a file, the answer lists the pictures nobody has read.
- A place in a picture stays on the out-of-date list while the file has unread pictures, because a new chart may repeat the old number.
- If a second reading of the same picture lacks an old number the first one had, one of the AIs is wrong. The number stays on the list and the AI is asked to look again; reading it the same way once more settles it. (Before this, the last reading won and could hide a real old number.)
- Reading a picture again doesn't bring back places people ticked, in whatever order or words the numbers are listed.
- People can see the picture next to its number on the page. It comes from the current version, only to people in the project, whole even if the file crops it.
- Pictures in one version share one checklist.
- Logos and icons (under 1.5% of a slide, or half a square inch in Word) are left out.

**Limits.** Relay can't tell whether an AI read a picture correctly. Pictures over 2 MB, formats AI apps can't show (EMF, TIFF, SVG alone), linked pictures, slide backgrounds, pictures used to fill a shape, and Word headers aren't handed over; the last three aren't mentioned to people either, nor is anything past the first 200 pictures. A picture that can't be handed over keeps places in pictures on the list until a person ticks them. Words in a picture can try to steer an AI; labels it reports are checked for that, the picture itself can't be.
