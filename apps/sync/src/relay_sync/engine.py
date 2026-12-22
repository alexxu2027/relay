"""Two-way sync between one local folder and one Relay project.

Rules (never lose work):
- Each synced file has a *base*: the Relay version and content hash this folder last agreed on.
- Only you changed it: upload as the next version (with expected_version = base, so a race
  with a collaborator is a 409, not an overwrite).
- Only the collaborator changed it: download the new version, unless the file is open in
  Office (then wait and say so).
- Both changed it: keep your file untouched and save theirs next to it as
  "Name (conflict vN from Who).ext". Nothing is uploaded until you resolve it: merge into
  your file, then delete the conflict copy. Your file then uploads as the next version.
- Deleting a local file does not delete it in Relay; it is downloaded again.
- A file that was archived, deleted or renamed in Relay is never uploaded again by itself and never
  removed from your computer; you get a note instead.
- Only top-level files are synced. Hidden files, Office lock files (~$...) and temp files are ignored.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

STATE_DIR = ".relay"
IGNORE_SUFFIXES = {".tmp", ".temp", ".crdownload", ".part"}
SETTLE_SECONDS = 2.0


@dataclass
class Report:
    uploaded: list[str] = field(default_factory=list)
    downloaded: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"uploaded {x}" for x in self.uploaded] + [f"downloaded {x}" for x in self.downloaded]
        out += [f"CONFLICT {x}" for x in self.conflicts] + [f"waiting: {x}" for x in self.waiting]
        out += [f"note: {x}" for x in self.warnings]
        return out


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_ignored(name: str) -> bool:
    return name.startswith((".", "~$")) or Path(name).suffix.lower() in IGNORE_SUFFIXES or " (conflict v" in name


def conflict_name(name: str, version: int, who: str) -> str:
    p = Path(name)
    safe_who = "".join(c for c in who if c.isalnum() or c in " -_")[:40] or "collaborator"
    return f"{p.stem} (conflict v{version} from {safe_who}){p.suffix}"


def lock_file_for(folder: Path, name: str) -> Path:
    """Office creates '~$' + name (first two characters replaced for long names) while a file is open."""
    return folder / ("~$" + name[2:] if len(name) > 7 else "~$" + name)


class Syncer:
    def __init__(self, folder: Path, server: str, token: str, project_id: str, client: httpx.Client | None = None):
        self.folder = Path(folder)
        self.server = server.rstrip("/")
        self.project_id = project_id
        self.state_path = self.folder / STATE_DIR / "state.json"
        self.http = client or httpx.Client(
            base_url=self.server,
            headers={"Authorization": f"Bearer {token}", "X-Relay-Client": "sync"},
            timeout=60,
        )

    # ---------------------------------------------------------------- state

    def load_state(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"files": {}, "conflicts": {}}

    def save_state(self, st: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    # ---------------------------------------------------------------- remote

    def _check(self, r: httpx.Response) -> httpx.Response:
        if r.status_code >= 400 and r.status_code != 409:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text
            raise RuntimeError(f"Relay returned {r.status_code}: {msg}")
        return r

    def remote_files(self) -> dict[str, dict]:
        st = self._check(self.http.get(f"/v1/projects/{self.project_id}/state")).json()
        return {f["name"]: f for f in st["files"]}

    def download(self, artifact_id: str, version: int) -> bytes:
        r = self._check(self.http.get(f"/v1/projects/{self.project_id}/files/{artifact_id}/content", params={"version": version}))
        return r.content

    def upload(self, name: str, data: bytes, expected_version: int) -> httpx.Response:
        return self._check(
            self.http.post(
                f"/v1/projects/{self.project_id}/files",
                files={"file": (name, data)},
                data={"expected_version": str(expected_version), "sha256": hashlib.sha256(data).hexdigest(), "note": "saved via folder helper"},
            )
        )

    def set_editing(self, name: str, release: bool = False) -> dict:
        f = self.remote_files().get(name)
        if f is None:
            raise RuntimeError(f"{name} is not in the project yet.")
        r = self._check(self.http.post(f"/v1/projects/{self.project_id}/files/{f['artifact_id']}/editing", json={"release": release}))
        if r.status_code == 409:
            raise RuntimeError(r.json()["message"])
        return r.json()

    # ---------------------------------------------------------------- local

    def _write_atomic(self, path: Path, data: bytes) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".relay-dl-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def local_files(self, now: float) -> dict[str, Path]:
        out = {}
        for p in self.folder.iterdir():
            if not p.is_file() or is_ignored(p.name):
                continue
            if now - p.stat().st_mtime < SETTLE_SECONDS:
                continue  # still being written; next pass
            out[p.name] = p
        return out

    # ---------------------------------------------------------------- sync

    def sync_once(self, me: str | None = None, now: float | None = None) -> Report:
        now = time.time() if now is None else now
        rep = Report()
        st = self.load_state()
        files, conflicts = st["files"], st["conflicts"]
        remote = self.remote_files()
        local = self.local_files(now)

        for name in sorted(set(remote) | set(local) | set(files)):
            if is_ignored(name):
                continue
            r, lp, base = remote.get(name), local.get(name), files.get(name)
            path = self.folder / name

            # A conflict stays open while its conflict copy exists.
            if name in conflicts:
                copy = self.folder / conflicts[name]["copy"]
                if copy.exists():
                    rep.waiting.append(f"{name}: resolve the conflict, then delete {copy.name}")
                    continue
                files[name] = {"version": conflicts[name]["version"], "sha256": conflicts[name]["sha256"]}
                base = files[name]
                del conflicts[name]

            if lp is None and path.exists():
                continue  # exists but still settling
            local_sha = sha256_file(lp) if lp else None

            if r is not None and r.get("editing") and r["editing"]["by"] != me and lp is not None and (base is None or local_sha != base["sha256"]):
                rep.warnings.append(f"{r['editing']['by']} is editing {name} (since {r['editing']['since']})")

            if r is None:
                if lp is not None and base is not None:
                    rep.warnings.append(f"{name} was archived, deleted or renamed in Relay. Your copy is untouched and isn't being uploaded")
                elif lp is not None:
                    self._push(name, lp, 0, files, conflicts, rep)
                continue

            if lp is None:
                self._pull(name, r, files, rep)
                continue

            if base is None:
                if local_sha == r["sha256"]:
                    files[name] = {"version": r["version"], "sha256": r["sha256"]}
                else:
                    self._conflict(name, r, conflicts, rep)
                continue

            local_changed = local_sha != base["sha256"]
            remote_changed = r["version"] != base["version"]
            if not local_changed and not remote_changed:
                continue
            if local_changed and not remote_changed:
                self._push(name, lp, base["version"], files, conflicts, rep)
            elif remote_changed and not local_changed:
                if lock_file_for(self.folder, name).exists():
                    rep.waiting.append(f"{name}: v{r['version']} from {r['uploaded_by']} is ready; close the file to receive it")
                    continue
                self._pull(name, r, files, rep)
            elif local_sha == r["sha256"]:
                files[name] = {"version": r["version"], "sha256": r["sha256"]}
            else:
                self._conflict(name, r, conflicts, rep)

        self.save_state(st)
        return rep

    def _push(self, name, lp: Path, expected: int, files, conflicts, rep: Report) -> None:
        data = lp.read_bytes()
        resp = self.upload(name, data, expected)
        if resp.status_code == 409:
            # A collaborator uploaded first: treat as both changed, never overwrite.
            r = self.remote_files().get(name)
            if r is not None:
                self._conflict(name, r, conflicts, rep)
            else:  # a file of this name is archived or in the trash
                rep.warnings.append(resp.json().get("message", f"{name} was not uploaded"))
            return
        body = resp.json()
        files[name] = {"version": body["version"], "sha256": body["sha256"]}
        if body.get("created", True):
            summary = body.get("analysis_summary")
            rep.uploaded.append(f"{name} v{body['version']}" + (f" ({summary})" if summary else ""))

    def _pull(self, name, r: dict, files, rep: Report) -> None:
        data = self.download(r["artifact_id"], r["version"])
        if hashlib.sha256(data).hexdigest() != r["sha256"]:
            raise RuntimeError(f"Downloaded {name} does not match its recorded hash; not saved.")
        self._write_atomic(self.folder / name, data)
        files[name] = {"version": r["version"], "sha256": r["sha256"]}
        rep.downloaded.append(f"{name} v{r['version']} from {r['uploaded_by']}")

    def _conflict(self, name, r: dict, conflicts, rep: Report) -> None:
        copy = conflict_name(name, r["version"], r["uploaded_by"])
        data = self.download(r["artifact_id"], r["version"])
        self._write_atomic(self.folder / copy, data)
        conflicts[name] = {"copy": copy, "version": r["version"], "sha256": r["sha256"]}
        rep.conflicts.append(
            f"{name}: you and {r['uploaded_by']} both changed it. Theirs (v{r['version']}) is saved as "
            f"'{copy}'. Your file was not uploaded. Merge, then delete the conflict copy."
        )
