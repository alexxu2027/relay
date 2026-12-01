# 0010. Relay stores files itself

**Status:** Accepted, 2026-11-30, by the owner

**Context.** The quickest way for two people to share files is a synced drive such as Google Drive. The owner may turn Relay into a company and wants the product to own the files, their versions and the change history. It should not depend on any single drive provider.

**Decision.** Relay stores every file version itself. A small helper on each computer watches a project folder and syncs saves with Relay. Third-party drives may later be offered as optional import sources, never as a requirement.

**Consequences.**
- We must build and maintain the sync helper, including conflict handling.
- Relay must be online for collaborators to reach it, so it needs hosting. That requires the owner's approval and uses free tiers first.
- We are responsible for backups, deletion and access control of stored files.

**Revisit if** sync reliability becomes a major cost, or users strongly prefer their existing drive.
