"""Change tracker tests on the synthetic fixture (spec tests E06, E07)."""

import json

import pytest

from relay_artifacts import diff_workbooks, extract_document, extract_workbook, find_stale_references, synthetic
from relay_artifacts.cli import main
from relay_artifacts.diff import formula_refs
from relay_artifacts.numbers import find_numbers, meaning_from_label


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    return synthetic.build(tmp_path_factory.mktemp("synthetic"))


@pytest.fixture(scope="module")
def v1(files):
    return extract_workbook(files.model_v1)


def _by_loc(changes):
    return {c.locator: c for c in changes}


# ---------- extraction ----------


def test_extract_reads_values_formulas_cache_and_labels(v1):
    c5 = v1.cells["Assumptions!C5"]
    assert c5.value == 420 and c5.formula is None and c5.label == "FY2027 base EBITDA ($m)"
    f20 = v1.cells["Valuation!F20"]
    assert f20.formula.startswith("=(Assumptions!C5")
    assert f20.value == 62 and not f20.cache_missing
    assert f20.label == "12-month target price ($)"


def test_inputs_are_not_modified(files):
    before = files.model_v1.read_bytes()
    extract_workbook(files.model_v1)
    assert files.model_v1.read_bytes() == before


def test_extract_deck_includes_titles_tables_and_notes(files):
    locs = {b.locator: b.text for b in extract_document(files.deck)}
    assert any(t == "12-month target $62" for t in locs.values())
    assert any("speaker notes" in loc for loc in locs)
    assert any(loc.endswith("r2c2") and t == "$420m" for loc, t in locs.items())


# ---------- diff ----------


def test_diff_finds_exactly_the_real_changes(files, v1):
    changes = _by_loc(diff_workbooks(v1, extract_workbook(files.model_v2)))
    assert set(changes) == {"Assumptions!C5", "Valuation!F20"}
    assert changes["Assumptions!C5"].kind == "value_changed"
    assert (changes["Assumptions!C5"].old_value, changes["Assumptions!C5"].new_value) == (420, 365)
    assert changes["Valuation!F20"].kind == "value_changed"
    assert (changes["Valuation!F20"].old_value, changes["Valuation!F20"].new_value) == (62, 51)


def test_formatting_only_change_is_ignored(files, v1):
    changes = _by_loc(diff_workbooks(v1, extract_workbook(files.model_v2)))
    assert "Assumptions!A1" not in changes


def test_unrecalculated_formula_is_flagged_not_trusted(files, v1):
    """E07: inputs changed but the saved result did not."""
    changes = _by_loc(diff_workbooks(v1, extract_workbook(files.model_v2_stale)))
    f20 = changes["Valuation!F20"]
    assert f20.kind == "possibly_stale"
    assert "inputs_changed_but_saved_result_did_not" in f20.flags
    assert f20.new_value == 62  # reported as what the file says, not recalculated


def test_missing_formula_cache_is_flagged(files, v1):
    """E07: formula saved without any result."""
    changes = _by_loc(diff_workbooks(v1, extract_workbook(files.model_v2_no_cache)))
    f20 = changes["Valuation!F20"]
    assert "cache_missing" in f20.flags
    assert f20.new_value is None


def test_same_file_has_no_changes(files, v1):
    assert diff_workbooks(v1, extract_workbook(files.model_v1)) == []


def test_formula_refs_handles_sheets_ranges_and_strings():
    refs = formula_refs("=SUM(B1:B3)+'My Sheet'!$C$5+\"A1\"", "Calc")
    assert refs == {"Calc!B1", "Calc!B2", "Calc!B3", "My Sheet!C5"}


# ---------- stale references (E06) ----------


@pytest.fixture(scope="module")
def stale(files, v1):
    v2 = extract_workbook(files.model_v2)
    docs = extract_document(files.deck) + extract_document(files.writeup)
    return find_stale_references(diff_workbooks(v1, v2), v2, docs)


def test_definite_stale_references_are_exactly_the_expected_ones(stale):
    definite = {(s.document, s.locator, s.matched_text) for s in stale if s.confidence == "definite"}
    assert definite == {
        ("Deck.pptx", "slide 1, Title 1", "$420m"),
        ("Deck.pptx", "slide 2, Body", "$62"),
        ("Deck.pptx", "slide 2, speaker notes", "$62"),
        ("Writeup.docx", "para 2", "$420,000,000"),
        ("Writeup.docx", "para 3", "$62"),
    }


def test_ambiguous_references_go_to_review(stale):
    review = {(s.document, s.locator) for s in stale if s.confidence == "review"}
    assert ("Deck.pptx", "slide 5, Body") in review
    assert any(loc.startswith("slide 6") for _, loc in review)
    assert len(review) == 2


def test_no_false_alarms(stale):
    flagged = {(s.document, s.locator) for s in stale}
    assert ("Deck.pptx", "slide 3, Body") not in flagged  # downside unchanged
    assert ("Deck.pptx", "slide 4, Body") not in flagged  # FY2028, different period
    assert ("Writeup.docx", "para 4") not in flagged  # 62% is not $62
    assert ("Writeup.docx", "para 6") not in flagged  # FY2028 $420 million


def test_suggestions_use_model_units(stale):
    s = next(s for s in stale if s.locator == "para 2")
    assert s.suggested == "$365m"
    s = next(s for s in stale if s.locator == "para 3")
    assert s.suggested == "$51"


# ---------- number parsing ----------


@pytest.mark.parametrize(
    "text,value,kind",
    [
        ("$365m", 365e6, "currency"),
        ("$365 million", 365e6, "currency"),
        ("$365,000,000", 365e6, "currency"),
        ("$1.2bn", 1.2e9, "currency"),
        ("62%", 62, "percent"),
        ("15.0x", 15, "multiple"),
        ("365,000,000", 365e6, "plain"),
    ],
)
def test_number_parsing(text, value, kind):
    (m,) = find_numbers(text)
    assert m.kind == kind and abs(m.value - value) < 1e-6


def test_years_are_not_numbers():
    assert find_numbers("FY2027 and 2028") == []


def test_label_meaning():
    m = meaning_from_label("FY2027 base EBITDA ($m)")
    assert (m.kind, m.scale, set(m.years)) == ("currency", 1e6, {2027})
    assert meaning_from_label("Base EV/EBITDA multiple (x)").kind == "multiple"


# ---------- CLI ----------


def test_cli_text_and_json(files, capsys):
    assert main([str(files.model_v1), str(files.model_v2), "--doc", str(files.deck), "--doc", str(files.writeup)]) == 0
    out = capsys.readouterr().out
    assert "2 cell change(s)" in out and "DEFINITE" in out and "REVIEW" in out
    assert main([str(files.model_v1), str(files.model_v2), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["changes"]) == 2


def test_cli_rejects_unsupported_files(tmp_path, capsys):
    bad = tmp_path / "x.csv"
    bad.write_text("a,b")
    assert main([str(bad), str(bad)]) == 2
