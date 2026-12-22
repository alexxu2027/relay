# ADR 0026: Archive, trash, and removal after 30 days

Date: 2026-12-22. Status: accepted.

**Problem.** Projects and files could be added but never renamed, set aside or removed.

**Decision.**
- **Archive** keeps everything readable. An archived project can't change. An archived file leaves the file list, the number checks and what AIs read. Owners archive projects; editors archive and rename files.
- **Delete** is for owners, needs the name typed, and moves the item to a trash for 30 days. Restoring checks the numbers again. After that the hourly cleanup removes it for good.
- AI connections and access tokens can do none of this.
- Stored contents are shared by hash, so one is erased only when no version in any project uses it. A database lock keeps an upload or a backup from starting to use it at the same moment.
- The folder helper never uploads a file again after it was archived, deleted or renamed in Relay, and never removes your copy. It tells you instead.

**Consequences.** Backups keep removed files until those backups are replaced (14 daily ones). Files in the trash count toward a project's storage until they are removed. `relay-admin cleanup` run by hand doesn't empty the trash; the app's timer does.
