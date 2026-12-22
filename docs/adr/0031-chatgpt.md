# ADR 0031: Working with ChatGPT

Date: 2026-12-22. Status: accepted, not yet tried with a real ChatGPT account.

**Problem.** Relay is meant to work with any AI (ADR 0012), but the connector had only been tried with Claude. OpenAI's documentation asks for a few things Relay didn't do.

**Decision.** One connector for every AI, with these additions:
- **Sign-in.** Every answer sent back to the app names the issuer (RFC 9207), the metadata says so and lists sign-in without a client secret, and `offline_access` is understood, so ChatGPT stays connected after the first hour.
- **`search` and `fetch`.** Two reading tools with the names and result shapes that ChatGPT's deep research and company knowledge look for. They cover the one project the connection was given.
- **`save_attached_file`.** ChatGPT hands a file to a tool as a temporary link. Relay downloads it itself, only over https, only from OpenAI's file hosts (`RELAY_FILE_HOSTS`), without following redirects, and only after checking that this connection may save.
- **AI calls run on worker threads.** The library ran them on the web server's main loop, so one slow file held up every page.

**Limits.**
- OpenAI decides which plans can add a custom server. On 2026-12-22 its help page named Business, Enterprise and Edu, and said nothing about Free, Go, Plus or Pro.
- OpenAI doesn't document which hosts its file links use. The list is our best guess; a refused host is named in the log and in the error.
- No documented way was found to hand a file from Relay to ChatGPT for editing. It can read the contents, but to edit a deck the person downloads it from Relay and attaches it in the chat.
- Client ID metadata documents are not supported; ChatGPT falls back to registering itself, as Claude does.
