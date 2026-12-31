"""compare --format md/csv publishes only what export would (RFC #169
section 4, finding F4; adversarial review of the export branch, findings
6/12/13/14/15): every run_id a published table carries -- its own
"run"/"replica" columns in (A), its own "run_ids" column in (B2), a new
"source_run_ids" column in (B1), which has no run_id column of its own at
all -- is opaqued the same way ``kernel_bench.export`` would on export,
not the raw table-footer line the earlier implementation used; the open,
unbounded ``layout`` field and a free-text accuracy error or warning are
reduced the same way ``export`` reduces them. Every cell -- in every
format -- is also safe against CSV formula injection and markdown
cell/row injection. ``--format text`` and ``--json`` are not "published"
the same way and keep every value raw, the same as before this file
existed."""

import csv
import io

import pytest

from conftest import load
from conftest import make_record as rec

compare = load("compare")


def _known_clock(record):
    """``compare_b2`` refuses a record outright when ``clock_policy.mode``
    is "unknown" (RFC #169 section 5) -- ``make_record``'s own default,
    since it has no way to know which a real run would report. A (B2)
    test needs at least one row to check anything, so it asks for a
    known mode instead."""
    return dict(record, clock_policy=dict(record["clock_policy"], mode="default"))


# -- cell-escaping helpers, tested directly (review findings 14/15) -------

@pytest.mark.parametrize("cell,expected", [
    ("=1+1", "'=1+1"),
    ("+1", "'+1"),
    ("-SUM(A1:A9)", "'-SUM(A1:A9)"),
    ("@cmd|'/c calc'!A1", "'@cmd|'/c calc'!A1"),
    ("\tdata", "'\tdata"),
    ("\rdata", "'\rdata"),
    ("plain text", "plain text"),
    ("-", "-"),  # the "no value" placeholder, never a formula.
    ("-3.14", "-3.14"),  # a negative number, not a formula.
    ("1e9", "1e9"),
])
def test_csv_safe_cell(cell, expected):
    assert compare._csv_safe_cell(cell) == expected  # noqa: SLF001 - the function under test


@pytest.mark.parametrize("cell,expected", [
    ("a|b", "a\\|b"),
    ("a\r\nb", "a b"),
    ("a\rb", "a b"),
    ("a\nb", "a b"),
    ("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
    ("back`tick", "back\\`tick"),
    ("[link](evil)", "\\[link\\](evil)"),
    ("back\\slash", "back\\\\slash"),
    # Review round 2 finding 13: "*", "_" and "~" are GFM emphasis/
    # strikethrough markers, escaped the same way "[", "]" and "`" are.
    ("*bold*", "\\*bold\\*"),
    ("a_b_c", "a\\_b\\_c"),
    ("~strike~", "\\~strike\\~"),
    # Review round 2 finding 13: GFM autolinks "www.", "scheme://" and
    # "@name" with no markdown syntax of its own -- each trigger is cut
    # by a zero-width space (invisible once rendered) right after its
    # first character, so none of them autolinks on its own.
    ("see www.example.com", "see w\u200bww.example.com"),
    ("http://evil", "http:\u200b//evil"),
    ("ask @someone", "ask @\u200bsomeone"),
])
def test_md_safe_cell(cell, expected):
    assert compare._md_safe_cell(cell) == expected  # noqa: SLF001 - the function under test


def test_csv_quotes_every_field_so_a_semicolon_locale_reader_cannot_split_a_cell():
    # Review round 2 finding 13: a reader configured for ";" as its field
    # separator (a semicolon-locale Excel) splits on a literal ";" even
    # though this writer uses ",". A cell like "a;=1+1" has no comma for
    # _csv_safe_cell's own prefix-only check to catch, but still reaches
    # such a reader as two unquoted fields, the second one a formula.
    # QUOTE_ALL makes every field -- including this one -- one double-
    # quoted token no separator character splits.
    table = compare._render_rows(["col"], [["a;=1+1"]], "csv")  # noqa: SLF001
    assert '"a;=1+1"' in table


# -- source_run_ids: a column, not a footer (review findings 6/12/13) -----

def test_format_table_a_md_opaques_the_run_and_replica_columns_in_place():
    # (A)'s table already has its own "run"/"replica" columns (round 3
    # finding 5); a published table redacts them in place -- the same
    # substitute export.ExportState would produce -- rather than adding a
    # second, redundant column next to the one that already exists.
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-alpha")]
    result = compare.compare_a(records)
    table = compare.format_table_a(result["rows"], "md")
    assert "run-alpha" not in table
    # Exactly a header, a separator and one body row -- no trailing
    # footer line of any kind (review finding 12: a two-line gap used to
    # make GFM parse the footer as part of the table; there is no footer
    # left to parse as one).
    assert len(table.splitlines()) == 3


def test_format_table_a_text_keeps_the_raw_run_id():
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-alpha")]
    result = compare.compare_a(records)
    table = compare.format_table_a(result["rows"])  # fmt="text" default
    assert "run-alpha" in table  # --format text is for this run's own operator, not for publishing.


def test_format_table_b2_csv_opaques_every_pooled_run_id():
    records = [_known_clock(rec("cublas", [1.0], run_id="run-one")),
               _known_clock(rec("cublas", [1.0], run_id="run-two"))]
    result = compare.compare_b2(records)
    assert result["rows"]  # both records have a known clock_policy.mode; neither is refused.
    table = compare.format_table_b2(result["rows"], "csv")
    assert "run-one" not in table
    assert "run-two" not in table
    assert "source_run_ids" not in table  # (B2) already has its own "run_ids" column (text/json); not duplicated.


def test_format_table_b2_text_keeps_the_raw_run_ids_column():
    records = [_known_clock(rec("cublas", [1.0], run_id="run-one"))]
    result = compare.compare_b2(records)
    assert result["rows"]
    table = compare.format_table_b2(result["rows"])
    assert "run-one" in table


def test_format_table_b1_md_has_a_source_run_ids_column():
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-beta")]
    summary = compare.summarize(records)
    table = compare.format_table(summary["rows"], "md")
    header = table.splitlines()[0]
    # Review round 2 finding 13: "_" is a GFM emphasis marker, escaped the
    # same way every other cell's own "_" is -- including the header's,
    # so the literal text in a rendered md table is "source\_run\_ids",
    # not "source_run_ids".
    assert "source\\_run\\_ids" in header
    assert "run-beta" not in table


def test_same_run_id_gets_the_same_substitute_across_rows_in_one_call():
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-gamma"),
               rec("triton", [1.0, 1.0, 1.0], run_id="run-gamma")]
    summary = compare.summarize(records)
    table = compare.format_table(summary["rows"], "csv")
    reader = list(csv.reader(io.StringIO(table)))
    col = reader[0].index("source_run_ids")
    substitutes = {row[col] for row in reader[1:]}
    assert len(substitutes) == 1  # one run_id, pooled into one group: one substitute.


# -- layout, accuracy error and warnings degrade the same way export does

def test_format_table_a_md_never_shows_the_raw_layout_object():
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-delta")]
    result = compare.compare_a(records)
    assert result["rows"][0]["layout"]  # the fixture's own layout is non-empty.
    table = compare.format_table_a(result["rows"], "md")
    # layout (kernel_bench/schemas/accelbench-v1alpha1.json) has no
    # declared children at all (RFC #169 section 3, PROVISIONAL):
    # export.is_bounded never keeps an unbounded field raw, and neither
    # does a published table.
    assert str(result["rows"][0]["layout"]) not in table


def test_format_table_a_md_reduces_accuracy_error_to_the_exception_type():
    # comparability.accuracy_error reads accuracy.error (the case's own
    # reference computation failing), not a per-output error -- the one
    # way compare_a's own "accuracy_error" field is ever set.
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-epsilon",
                   accuracy={"reference": "float64", "outputs": {},
                             "error": "reference: ValueError: /home/alice/ref.npy not found"})]
    result = compare.compare_a(records)
    assert result["rows"][0]["accuracy_error"]
    table = compare.format_table_a(result["rows"], "md")
    assert "/home/alice" not in table
    assert "ValueError" in table


def test_format_table_a_md_reduces_warnings_to_a_count():
    records = [rec("cublas", [0.5, 0.5, 0.5], run_id="run-zeta", launch_bound=True)]
    result = compare.compare_a(records)
    row = result["rows"][0]
    row["warnings"] = [f"{row['shape']} in run {row['run_id']} replica 0: an unbalanced schedule"]
    table = compare.format_table_a([row], "md")
    assert "run-zeta" not in table
    assert "1 warning(s)" in table


# -- the generated CSV is actually valid RFC 4180, not a footer-as-comment

# -- finding 3: a published table never carries more than export would --

def test_published_shape_cell_is_the_same_substitute_export_record_would_produce():
    # Review round 2 finding 1 reclassified shape.id from "keep" to
    # "replace": export --public always substitutes it now, regardless of
    # whether a given id happens to look internal. A published (md/csv)
    # table must show exactly that substitute -- never the fixture's own
    # raw "GS1" -- in every one of the three comparisons, confirming
    # format_table/_a/_b2 run each row's own record through
    # export.export_record before reading its shape cell (review round 2
    # finding 3), the same guarantee a direct 'kernel-bench export
    # --public' call already has.
    export_mod = load("export")
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-iota")]
    expected = export_mod.export_record(records[0], export_mod.ExportState())["shape"]["id"]
    assert expected != "GS1"

    summary = compare.summarize(records)
    table = compare.format_table(summary["rows"], "md")
    assert "GS1" not in table
    assert expected in table

    a_result = compare.compare_a(records)
    a_table = compare.format_table_a(a_result["rows"], "csv")
    assert "GS1" not in a_table
    assert expected in a_table

    b2_records = [_known_clock(rec("cublas", [1.0], run_id="run-iota"))]
    b2_result = compare.compare_b2(b2_records)
    b2_table = compare.format_table_b2(b2_result["rows"], "md")
    assert "GS1" not in b2_table
    assert expected in b2_table


def test_format_table_a_and_b2_md_text_keep_the_raw_shape_id():
    # --format text is for this run's own operator, not for publishing
    # (the same rule test_format_table_a_text_keeps_the_raw_run_id
    # already checks for run_id).
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-kappa")]
    a_result = compare.compare_a(records)
    assert "GS1" in compare.format_table_a(a_result["rows"])

    b2_records = [_known_clock(rec("cublas", [1.0], run_id="run-kappa"))]
    b2_result = compare.compare_b2(b2_records)
    assert "GS1" in compare.format_table_b2(b2_result["rows"])


def test_compare_a_and_b2_still_compute_from_the_real_record_for_md():
    # The comparison itself (medians, ratios, accuracy) must keep reading
    # the real record even when the table that follows is published --
    # only the display columns export_record replaces are redacted, not
    # the numbers this module computes from the raw timing data.
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-lambda")]
    a_result = compare.compare_a(records)
    assert a_result["rows"][0]["ratios"] == [1.0, 1.0, 1.0]  # unredacted, even though the table will be md/csv.
    compare.format_table_a(a_result["rows"], "md")  # does not raise, does not change a_result's own rows.
    assert a_result["rows"][0]["ratios"] == [1.0, 1.0, 1.0]


def test_csv_round_trips_through_the_standard_library_reader():
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-theta"),
               rec("triton", [1.1, 1.1, 1.1], run_id="run-theta")]
    summary = compare.summarize(records)
    table = compare.format_table(summary["rows"], "csv")
    reader = list(csv.reader(io.StringIO(table)))
    assert len(reader) == 1 + len(summary["rows"])  # header + one row per record, no extra lines.
    width = len(reader[0])
    assert all(len(row) == width for row in reader)  # every row has exactly as many fields as the header.
