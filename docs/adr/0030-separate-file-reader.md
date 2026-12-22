# ADR 0030: Uploaded files are read in a separate process

Date: 2026-12-22. Status: accepted.

**Problem.** Office files are complicated and come from other people. They were parsed inside the app, next to the database password and every project's files, so a bug in a parser could have reached all of it.

**Decision.** `relay_artifacts/worker.py` reads files in its own process, started by `relay_api/reader.py`.
- It gets a file path and answers in JSON. Relay checks every value that comes back, and never unpickles anything.
- Its environment is empty: no database address, no secrets.
- In Python it can open only the file it was given and Python's own files, can't write, can't use the network and can't start programs.
- Windows runs it at low integrity (it can't change the person's files) in a job with 2 GB of memory and no room for another process. Linux limits memory and file writing.
- One process per upload or page, then it is ended, so one project's file can't affect another's. 60 seconds per file, four at once. The next process is started ahead of time.

**What it costs.** Starting a process takes about a second, usually ahead of time, and a large model takes a little longer to hand over.

**Limits.** The Python rules hold against bugs like "this document makes the parser open another file". They would not hold against hostile machine code running through a bug in the XML parser's C code: that could still read files this Windows account can read, though not change them. A separate account or a container would close that; do it before hosting for people we don't know. `RELAY_READER=inline` turns the separate process off.
