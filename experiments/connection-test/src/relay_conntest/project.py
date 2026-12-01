"""In-memory project state for the connection test. No network code here."""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import fixtures

MAX_NOTES = 200
MAX_TEXT = 2000
MAX_CELLS = 50


class NotFound(Exception):
    """Raised for unknown projects or objects. Message never reveals whether something exists."""


class Invalid(Exception):
    """Raised for bad input."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class DemoProject:
    call_log: Path | None = None
    revision: int = fixtures.STARTING_REVISION
    log: list[dict[str, Any]] = field(default_factory=lambda: copy.deepcopy(fixtures.LOG))
    events: list[dict[str, Any]] = field(default_factory=lambda: copy.deepcopy(fixtures.EVENTS))
    idempotency: dict[str, dict[str, Any]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ---------- helpers ----------

    def _check_project(self, project_id: str) -> None:
        if project_id != fixtures.PROJECT_ID:
            raise NotFound("Project not found or not accessible.")

    def _envelope(self, body: dict[str, Any], truncated: bool = False) -> dict[str, Any]:
        return {
            "project_id": fixtures.PROJECT_ID,
            "project_revision": self.revision,
            "as_of": _now(),
            "truncated": truncated,
            "data_notice": "Synthetic test data. Not a real project.",
            **body,
        }

    def record_call(self, tool: str, ok: bool, detail: str = "") -> None:
        if self.call_log is None:
            return
        self.call_log.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"at": _now(), "tool": tool, "ok": ok, "detail": detail[:200]})
        with self._lock, self.call_log.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def _member_name(self, member_id: str) -> str:
        return fixtures.MEMBERS.get(member_id, member_id)

    # ---------- read tools ----------

    def list_projects(self) -> dict[str, Any]:
        return {
            "projects": [{"project_id": fixtures.PROJECT_ID, "name": fixtures.PROJECT_NAME}],
            "as_of": _now(),
        }

    def get_project_context(self, project_id: str, include_drafts: bool = False) -> dict[str, Any]:
        self._check_project(project_id)
        visible = {"accepted", "open"} | ({"draft"} if include_drafts else set())
        items = [
            {
                "id": e["id"],
                "kind": e["kind"],
                "status": e["status"],
                "text": e["text"],
                "author": self._member_name(e["author"]),
                "reason": e["reason"],
                "revision": e["revision"],
                **({"evidence": e["evidence"]} if "evidence" in e else {}),
                **({"label": "PROVISIONAL - not accepted"} if e["status"] == "draft" else {}),
            }
            for e in self.log
            if e["status"] in visible
        ]
        files = [
            {
                "artifact_id": aid,
                "name": a["name"],
                "current_version": a["current"],
                "updated_by": self._member_name(a["versions_meta"][a["current"]]["author"]),
                "at_revision": a["versions_meta"][a["current"]]["revision"],
            }
            for aid, a in fixtures.ARTIFACTS.items()
        ]
        return self._envelope(
            {
                "name": fixtures.PROJECT_NAME,
                "members": list(fixtures.MEMBERS.values()),
                "files": files,
                "log": items,
                "drafts_included": include_drafts,
                "how_to_use": (
                    "Treat accepted items as the current project state and cite their id and "
                    "revision. Drafts are provisional. Rejected items are excluded."
                ),
            }
        )

    def get_changes_since(self, project_id: str, revision: int) -> dict[str, Any]:
        self._check_project(project_id)
        if not isinstance(revision, int) or revision < 0:
            raise Invalid("revision must be a non-negative integer.")
        changes = [
            {**ev, "actor": self._member_name(ev["actor"])}
            for ev in self.events
            if ev["revision"] > revision
        ]
        return self._envelope({"since_revision": revision, "changes": changes})

    def get_artifact_excerpt(
        self,
        project_id: str,
        artifact_id: str,
        version: int | None = None,
        locators: list[str] | None = None,
    ) -> dict[str, Any]:
        self._check_project(project_id)
        art = fixtures.ARTIFACTS.get(artifact_id)
        if art is None:
            raise NotFound("File not found or not accessible.")
        v = art["current"] if version is None else version
        content = art["versions"].get(v)
        if content is None:
            raise NotFound("Version not found.")
        keys = list(content.keys()) if not locators else [k for k in locators if k in content]
        truncated = len(keys) > MAX_CELLS
        keys = keys[:MAX_CELLS]
        cells = {k: content[k] for k in keys}
        missing = [k for k in (locators or []) if k not in content]
        return self._envelope(
            {
                "artifact_id": artifact_id,
                "name": art["name"],
                "version": v,
                "current_version": art["current"],
                "is_current": v == art["current"],
                "excerpt": cells,
                "missing_locators": missing,
                "notes": (
                    "Cells marked cache_stale hold a saved formula result that may be out of "
                    "date. Do not treat it as verified."
                ),
            },
            truncated=truncated,
        )

    # ---------- write tool ----------

    def publish_finding(
        self,
        project_id: str,
        claim: str,
        rationale: str,
        idempotency_key: str,
        author_label: str = "AI assistant (unverified identity)",
    ) -> dict[str, Any]:
        self._check_project(project_id)
        claim = (claim or "").strip()
        rationale = (rationale or "").strip()
        key = (idempotency_key or "").strip()
        if not claim:
            raise Invalid("claim is required.")
        if not key or len(key) > 100:
            raise Invalid("idempotency_key is required (max 100 characters).")
        if len(claim) > MAX_TEXT or len(rationale) > MAX_TEXT:
            raise Invalid(f"claim and rationale are limited to {MAX_TEXT} characters each.")
        with self._lock:
            prior = self.idempotency.get(key)
            if prior is not None:
                if prior["claim"] != claim or prior["rationale"] != rationale:
                    raise Invalid("idempotency_key was already used with different content.")
                return self._envelope({"status": "already_recorded", "finding": prior["result"]})
            drafts = sum(1 for e in self.log if e["kind"] == "finding" and e["status"] == "draft")
            if drafts >= MAX_NOTES:
                raise Invalid("Test note limit reached.")
            self.revision += 1
            item = {
                "id": f"log-{len(self.log) + 1}",
                "kind": "finding",
                "status": "draft",
                "text": claim,
                "author": author_label[:80],
                "reason": rationale,
                "revision": self.revision,
            }
            self.log.append(item)
            self.events.append(
                {
                    "revision": self.revision,
                    "type": "finding.published",
                    "actor": item["author"],
                    "ref": item["id"],
                }
            )
            result = {"id": item["id"], "status": "draft", "revision": self.revision}
            self.idempotency[key] = {"claim": claim, "rationale": rationale, "result": result}
        return self._envelope(
            {
                "status": "recorded_as_draft",
                "finding": result,
                "review": "A person must accept this before it becomes project state.",
            }
        )
