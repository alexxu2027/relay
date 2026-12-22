# Trying Relay with ChatGPT

About 10 minutes, on a computer, with your own ChatGPT account. Use the "Guard test" project, not real work.

1. Open https://chatgpt.com/plugins, press the plus button and choose **Add custom MCP server**. If that option isn't there, your plan doesn't have it. Stop here and write down the plan.
2. Name it Relay. Server URL: the connector address from the project's "People and setup" page (it ends in `/mcp`). Sign-in: OAuth.
3. ChatGPT warns about custom servers. Accept, then sign in to Relay, pick "Guard test" and tick the box that allows changes.
4. Start a new chat, type @ and choose Relay. Try these, and note what happens:

| Ask | Should happen |
|---|---|
| What's in this Relay project? | Names the files and notes |
| Search Relay for a word you know is in a file | Finds the file |
| Add a question to Relay: "Is this from ChatGPT?" | Asks you first, then it shows in Relay as a draft |
| Attach a small .md file and say: save this to Relay as chatgpt-test.md | Asks first, then the file is in Relay. If it says Relay doesn't take files from an address, note the address |
| The same questions after more than an hour | Still works without signing in again |

5. Run the prompts from `guard-test.md` as well.

Write the results in `ISSUES.md` under U1 and U5.
