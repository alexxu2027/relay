"""Domain tests for the connection-test project (no network)."""

import json

import pytest

from relay_conntest import fixtures
from relay_conntest.project import DemoProject, Invalid, NotFound

PID = fixtures.PROJECT_ID


@pytest.fixture
def project(tmp_path):
    return DemoProject(call_log=tmp_path / "calls.jsonl")


def test_unknown_project_is_not_found_without_detail(project):
    with pytest.raises(NotFound) as exc:
        project.get_project_context("someone-elses-project")
    assert "someone-elses-project" not in str(exc.value)


def test_context_excludes_drafts_and_rejected_by_default(project):
    project.publish_finding(PID, "Draft claim", "why", "k1")
    ctx = project.get_project_context(PID)
    statuses = {item["status"] for item in ctx["log"]}
    assert statuses <= {"accepted", "open"}
    assert all("catalyst" not in item["text"] for item in ctx["log"])  # rejected item absent


def test_context_includes_labeled_drafts_on_request(project):
    project.publish_finding(PID, "Draft claim", "why", "k1")
    ctx = project.get_project_context(PID, include_drafts=True)
    drafts = [i for i in ctx["log"] if i["status"] == "draft"]
    assert len(drafts) == 1
    assert drafts[0]["label"].startswith("PROVISIONAL")
    assert all(i["status"] != "rejected" for i in ctx["log"])


def test_context_reports_current_file_versions_and_revision(project):
    ctx = project.get_project_context(PID)
    model = next(f for f in ctx["files"] if f["artifact_id"] == "model")
    assert model["current_version"] == 2
    assert model["updated_by"] == "User B"
    assert ctx["project_revision"] == fixtures.STARTING_REVISION


def test_changes_since_returns_only_later_events(project):
    changes = project.get_changes_since(PID, 3)["changes"]
    assert [c["revision"] for c in changes] == [4, 5]


def test_changes_since_rejects_negative_revision(project):
    with pytest.raises(Invalid):
        project.get_changes_since(PID, -1)


def test_excerpt_marks_stale_formula_cache(project):
    ex = project.get_artifact_excerpt(PID, "model", locators=["Valuation!F20"])
    cell = ex["excerpt"]["Valuation!F20"]
    assert cell["value"] == 51 and cell["cache_stale"] is True
    assert ex["is_current"] is True


def test_excerpt_old_version_is_marked_not_current(project):
    ex = project.get_artifact_excerpt(PID, "model", version=1, locators=["Assumptions!C5", "Nope!A1"])
    assert ex["excerpt"]["Assumptions!C5"]["value"] == 420
    assert ex["is_current"] is False
    assert ex["missing_locators"] == ["Nope!A1"]


def test_excerpt_unknown_file_or_version_not_found(project):
    with pytest.raises(NotFound):
        project.get_artifact_excerpt(PID, "secret-file")
    with pytest.raises(NotFound):
        project.get_artifact_excerpt(PID, "model", version=99)


def test_publish_is_draft_and_bumps_revision(project):
    r = project.publish_finding(PID, "Claim", "Reason", "key-1")
    assert r["finding"]["status"] == "draft"
    assert r["project_revision"] == fixtures.STARTING_REVISION + 1
    events = project.get_changes_since(PID, fixtures.STARTING_REVISION)["changes"]
    assert events[-1]["type"] == "finding.published"


def test_publish_retry_with_same_key_does_not_duplicate(project):
    a = project.publish_finding(PID, "Claim", "Reason", "key-1")
    b = project.publish_finding(PID, "Claim", "Reason", "key-1")
    assert b["status"] == "already_recorded"
    assert a["finding"] == b["finding"]
    assert project.revision == fixtures.STARTING_REVISION + 1


def test_publish_same_key_different_content_is_rejected(project):
    project.publish_finding(PID, "Claim", "Reason", "key-1")
    with pytest.raises(Invalid):
        project.publish_finding(PID, "Other claim", "Reason", "key-1")


@pytest.mark.parametrize(
    "claim,key",
    [("", "k"), ("x", ""), ("x" * 2001, "k"), ("x", "k" * 101)],
)
def test_publish_validates_input(project, claim, key):
    with pytest.raises(Invalid):
        project.publish_finding(PID, claim, "r", key)


def test_fixture_data_is_not_mutated_between_projects(project):
    project.publish_finding(PID, "Claim", "Reason", "key-1")
    fresh = DemoProject()
    assert fresh.revision == fixtures.STARTING_REVISION
    assert len(fresh.log) == len(fixtures.LOG)


def test_call_log_records_tool_names_not_contents(project):
    project.record_call("publish_finding", ok=True)
    line = json.loads(project.call_log.read_text(encoding="utf-8").strip())
    assert set(line) == {"at", "tool", "ok", "detail"}
