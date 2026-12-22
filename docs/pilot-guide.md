# Joining a Relay project

Relay keeps a team's files, decisions and changes in one place, and lets each person's own AI read them. When a teammate or their AI changes the model, yours can see what changed and why. Nobody forwards files.

## Set up (about 10 minutes)

1. **Open the invite link** your teammate sent you and choose to create an account. The link works once and expires after 3 days.
2. **Connect Claude.** In Claude's settings, find Connectors, add a custom connector, and paste the connector address your teammate gives you (it ends in `/mcp`). Claude warns that it hasn't checked this connector; it says that about every custom one.
3. **Choose the project** on the page that opens, and tick the box that lets Claude make changes. That page also shows where access is being sent. It should be a `claude.ai` or `claude.com` address.
4. **Try it.** In a new chat: "What's the latest in our Relay project?"

## Everyday use

| You want to | Say to Claude |
|---|---|
| Catch up | "What changed in Relay since I last looked?" |
| Change a file | "Open the model from Relay, change X to Y, and save it. The reason is ..." |
| Fix old numbers | "Which slides still show old numbers? Fix them and save the deck." |
| Agree with a teammate's change | "I agree with the latest model." |
| Record a decision | "Add a draft decision to Relay: ..." |

You can also do all of this on the project page, including uploading a file you edited yourself.

## Good to know

- **Nothing is overwritten.** Every version is kept. If you both change the same file, the second save is refused and Claude gets the newer file to redo the change on.
- **Read before you approve.** Claude asks before it changes anything.
- **Files can contain text aimed at an AI.** Relay warns when it spots some, but it doesn't catch everything.
- **It's a pilot.** Relay runs on your teammate's PC, so it's offline when that PC is. There's no password reset yet. Keep your own copy of anything important, and don't upload confidential material.
