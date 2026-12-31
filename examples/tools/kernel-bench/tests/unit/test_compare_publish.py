"""compare --format md/csv publishes only what export would (RFC #169
section 4, finding F4): every run_id a published table carries -- its own
"run"/"replica" columns in (A), its own "run_ids" column in (B2), a
"source_run_ids" column in (B1), which has no run_id column of its own at
all -- is opaqued the same way ``kernel_bench.export`` would on export;
the ``layout`` field and a free-text accuracy error or warning are
reduced the same way ``export`` reduces them. Every cell -- in every
format -- is also safe against CSV formula injection and markdown
cell/row injection. ``--format text`` and ``--json`` are not "published"
the same way and keep every row field raw; the underscore-prefixed
internal bookkeeping keys (``_sample``, ``_units``, ``_collided_ids``)
are a different matter and never reach either format's own output."""

import csv
import io
import re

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


# -- cell-escaping helpers, tested directly ------------------------------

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
    # "*", "_" and "~" are GFM emphasis/strikethrough markers, escaped
    # the same way "[", "]" and "`" are.
    ("*bold*", "\\*bold\\*"),
    ("a_b_c", "a\\_b\\_c"),
    ("~strike~", "\\~strike\\~"),
    # GFM autolinks "www.", "scheme://" and "@name" with no markdown
    # syntax of its own -- each trigger is cut
    # by a zero-width space (invisible once rendered) right after its
    # first character, so none of them autolinks on its own.
    ("see www.example.com", "see w\u200bww.example.com"),
    ("http://evil", "http:\u200b//evil"),
    ("ask @someone", "ask @\u200bsomeone"),
])
def test_md_safe_cell(cell, expected):
    assert compare._md_safe_cell(cell) == expected  # noqa: SLF001 - the function under test


def test_csv_quotes_every_field_so_a_semicolon_locale_reader_cannot_split_a_cell():
    # A reader configured for ";" as its field separator (a semicolon-
    # locale Excel) splits on a literal ";" even though this writer uses
    # ",". QUOTE_ALL makes every field one double-quoted token, which a
    # reader that correctly implements RFC 4180's doubled-quote escaping
    # never splits on an in-cell ";" either way -- but _csv_safe_cell's
    # own ";"-neutralising (the next test) still runs, so the
    # text right after the ";" is never a bare formula character even if
    # the reader gets that escaping rule wrong.
    table = compare._render_rows(["col"], [["a;plain text"]], "csv")  # noqa: SLF001
    assert '"a;plain text"' in table


def test_csv_safe_cell_neutralises_a_formula_after_an_in_cell_semicolon_too():
    # QUOTE_ALL alone assumes the reader's own quote-escaping is
    # correct; a semicolon-locale reader that instead splits a quoted
    # cell at a literal ";" inside it still must not find a bare formula
    # character starting what it then treats as the next field -- not
    # only at the cell's own first character, which _csv_safe_cell's
    # prefix check already covers. "b" here stands in for a middle
    # column: the formula character is never the first thing in the
    # whole cell, only right after an in-cell ";".
    assert compare._csv_safe_cell("a;=1+1;b") == "a;'=1+1;b"  # noqa: SLF001
    assert compare._csv_safe_cell("x;+1;y;-SUM(A1)") == "x;'+1;y;'-SUM(A1)"  # noqa: SLF001
    assert compare._csv_safe_cell("plain;text") == "plain;text"  # noqa: SLF001 - no formula char follows ";"


# -- source_run_ids: a column, not a footer -------------------------------

def test_format_table_a_md_opaques_the_run_and_replica_columns_in_place():
    # (A)'s table already has its own "run"/"replica" columns; a
    # published table redacts them in place -- the same
    # substitute export.ExportState would produce -- rather than adding a
    # second, redundant column next to the one that already exists.
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-alpha")]
    result = compare.compare_a(records)
    table = compare.format_table_a(result["rows"], "md")
    assert "run-alpha" not in table
    # Exactly a header, a separator and one body row -- no trailing
    # footer line of any kind, and so no two-line gap of the kind that
    # would make GFM parse a footer as part of the table either.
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


def test_format_table_b2_md_does_not_abort_on_a_real_four_part_library_version():
    # "9.15.1.9" is a real nvidia-cudnn-cu13 release (PyPI's own release
    # history starts this package at minor 12); it has exactly four
    # dot-separated numeric parts, each 0-255, so it parses exactly
    # like an IPv4 address to a scanner with no column context -- export
    # itself already exempts this exact package and major.minor pair
    # from this same false positive (export._four_part_version_exempt,
    # keyed by export._FOUR_PART_VERSION_MAJOR_MINORS); the rendered
    # "versions (differing only)" column needs the identical exemption,
    # or the whole table aborts on an ordinary record export itself
    # would accept without complaint. The second record's own version
    # ("9.20.0.1") is a different, also-exempt minor -- "9.5.1.17" (the
    # minor this test used before) never shipped under this package
    # name at all, so it must not be used as the "real version" example
    # here either.
    one = _known_clock(rec("cublas", [1.0], run_id="run-one"))
    one["toolchain"] = dict(one["toolchain"], versions={"nvidia-cudnn-cu13": "9.15.1.9"})
    two = _known_clock(rec("cublas", [1.0], run_id="run-two"))
    two["toolchain"] = dict(two["toolchain"], versions={"nvidia-cudnn-cu13": "9.20.0.1"})
    result = compare.compare_b2([one, two])
    assert result["rows"]
    table = compare.format_table_b2(result["rows"], "md")  # must not raise PublicExportLeak
    assert "9.15.1.9" in table and "9.20.0.1" in table


def test_format_table_b2_md_does_not_abort_on_a_prerelease_or_dev_dated_version():
    # A pre-release/dev-dated version string ("3.3.0rc1",
    # "2.7.0.dev20250101") has at least two dots and a letter after the
    # last digit run -- the exact shape the generic "internal hostname"
    # pattern looks for. export's own leak scanner already exempts
    # toolchain.versions' own children by value (export._VERSION_RELEASE_RE's
    # release-shape match, not by package name the way the IPv4
    # exemption above is scoped); the rendered "versions (differing
    # only)" column needs the same per-value exemption, or the whole
    # table aborts on an ordinary record export itself would accept
    # without complaint.
    one = _known_clock(rec("cublas", [1.0], run_id="run-one"))
    one["toolchain"] = dict(one["toolchain"], versions={"torch": "3.3.0rc1"})
    two = _known_clock(rec("cublas", [1.0], run_id="run-two"))
    two["toolchain"] = dict(two["toolchain"], versions={"torch": "2.7.0.dev20250101"})
    result = compare.compare_b2([one, two])
    assert result["rows"]
    table = compare.format_table_b2(result["rows"], "md")  # must not raise PublicExportLeak
    assert "3.3.0rc1" in table and "2.7.0.dev20250101" in table


def test_format_table_b2_md_still_catches_a_real_ipv4_address_elsewhere_in_the_row():
    # The exemption's own boundary: it is scoped to the versions column
    # alone, by header name, not granted to the whole row. Every column
    # format_table_b2 itself builds is now governed by export (dtype,
    # for example, has its own closed allow list, so an address-shaped
    # string there would be substituted long before the rendered-cell
    # scanner ever saw it raw) -- exercising _render_rows/
    # _scan_rendered_cells_for_leaks directly, with a hand-built row,
    # is what actually proves the scanner's own column-scoped exemption,
    # independent of whether any real record field could still carry an
    # ungoverned address-shaped string through to this point.
    header = ["accelerator", "versions (differing only)"]
    body = [["acc-0", ".".join(("10", "20", "30", "40"))]]  # never a contiguous literal; see test_export.py's own convention
    # Exempt when the column is named in version_columns (the real
    # "versions (differing only)" case).
    compare._render_rows(header, body, "md", version_columns={"versions (differing only)"})  # noqa: SLF001
    # The exact same cell, in the exact same column, raises the moment
    # that column is not in version_columns -- the exemption is scoped
    # by column name, not granted to the whole row.
    with pytest.raises(compare.export_mod.PublicExportLeak):
        compare._render_rows(header, body, "md", version_columns=frozenset())  # noqa: SLF001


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
    # "_" is a GFM emphasis marker, escaped the same way every other
    # cell's own "_" is -- including the header's,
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
    # layout (kernel_bench/schemas/accelbench-v1alpha1.json) is
    # x-public: "replace" (RFC #169 section 3): export never keeps it
    # raw, and neither does a published table.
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


def test_format_table_a_md_keeps_the_base_label_for_an_unlisted_baseline_impl():
    # The "(base)" annotation must survive publishing even when the row's
    # own implementation name is not on impl's own allow list (so it is
    # opaqued to a per-export token): comparing the *published* token
    # against the row's own raw baseline name can never match, which
    # would silently drop "(base)" the moment the real implementation is
    # unlisted -- compared here against the row's own raw impl/baseline
    # instead, while still displaying the published token.
    records = [rec("svc-kernelbench-internal", [1.0, 1.0, 1.0], run_id="run-theta")]
    result = compare.compare_a(records, baseline="svc-kernelbench-internal")
    row = result["rows"][0]
    assert row["impl"] == row["baseline"] == "svc-kernelbench-internal"
    table = compare.format_table_a(result["rows"], "md")
    assert "svc-kernelbench-internal" not in table
    assert "(base)" in table


def test_format_table_md_keeps_the_base_label_for_an_unlisted_baseline_impl():
    records = [rec("svc-kernelbench-internal", [1.0, 1.0, 1.0], run_id="run-iota")]
    summary = compare.summarize(records, baseline="svc-kernelbench-internal")
    row = summary["rows"][0]
    assert row["impl"] == row["baseline"] == "svc-kernelbench-internal"
    table = compare.format_table(summary["rows"], "md")
    assert "svc-kernelbench-internal" not in table
    assert "(base)" in table


def test_format_table_b2_md_keeps_the_base_label_for_an_unlisted_baseline_impl():
    records = [_known_clock(rec("svc-kernelbench-internal", [1.0, 1.0, 1.0], run_id="run-kappa"))]
    result = compare.compare_b2(records, baseline="svc-kernelbench-internal")
    row = result["rows"][0]
    assert row["impl"] == row["baseline"] == "svc-kernelbench-internal"
    table = compare.format_table_b2(result["rows"], "md")
    assert "svc-kernelbench-internal" not in table
    assert "(base)" in table


def test_format_table_a_md_reduces_warnings_to_a_count():
    records = [rec("cublas", [0.5, 0.5, 0.5], run_id="run-zeta", launch_bound=True)]
    result = compare.compare_a(records)
    row = result["rows"][0]
    row["warnings"] = [f"{row['shape']} in run {row['run_id']} replica 0: an unbalanced schedule"]
    table = compare.format_table_a([row], "md")
    assert "run-zeta" not in table
    assert "1 warning(s)" in table


# -- the generated CSV is actually valid RFC 4180, not a footer-as-comment

# -- a published table never carries more than export would --

def test_published_shape_cell_keeps_a_builtin_id_raw_and_prints_its_dims():
    # GS1 (this fixture's own shape) is one of shapes.py's real
    # built-in rows, on shape.id's own "x-public-allow" list -- RFC
    # finding F4 needs a published table to still say what was measured,
    # so a known id crosses raw with its dims printed next to it, in
    # every one of the three comparisons, not opaqued into a token with
    # no information left in it at all.
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-iota")]

    summary = compare.summarize(records)
    table = compare.format_table(summary["rows"], "md")
    assert "GS1(M=1024,N=1024,K=1024)" in table

    a_result = compare.compare_a(records)
    a_table = compare.format_table_a(a_result["rows"], "csv")
    assert "GS1(M=1024,N=1024,K=1024)" in a_table

    b2_records = [_known_clock(rec("cublas", [1.0], run_id="run-iota"))]
    b2_result = compare.compare_b2(b2_records)
    b2_table = compare.format_table_b2(b2_result["rows"], "md")
    assert "GS1(M=1024,N=1024,K=1024)" in b2_table


def test_format_table_b1_validates_every_pooled_record_not_only_the_displayed_one():
    # A (B1) row pools more than one record (here, two units of
    # the same case/impl/toolchain); only the first one's cells are ever
    # displayed, but every one of them must still "pass 'kernel-bench
    # export --public'" the way cli.py's own error message already
    # claims. A corrupt case_id (breaks the schema's own 64-hex pattern)
    # on the *second* unit's record -- never read into any displayed
    # cell -- must still abort publishing, the same as if it were the
    # first.
    good = rec("cublas", [1.0, 1.0, 1.0], run_id="run-one")
    bad = rec("cublas", [1.0, 1.0, 1.0], run_id="run-two")
    bad["case_id"] = "not-a-valid-sha256-digest"
    row = compare._row(good, None, "cublas",
                        {"u1": {"cublas": good}, "u2": {"cublas": bad}}, [], toolchain="upstream")
    assert row["_units"] == [good, bad]
    with pytest.raises(compare.record_mod.InvalidRecord):
        compare._export_sample(row, compare.export_mod.ExportState())  # noqa: SLF001


def test_format_table_b1_still_publishes_when_every_pooled_record_is_clean():
    # This safeguard must not make an otherwise-valid, multi-unit row
    # unpublishable: two clean units of the same case/impl/toolchain
    # still produce a table.
    good_a = rec("cublas", [1.0, 1.0, 1.0], run_id="run-one")
    good_b = rec("cublas", [1.0, 1.0, 1.0], run_id="run-two")
    row = compare._row(good_a, None, "cublas",
                        {"u1": {"cublas": good_a}, "u2": {"cublas": good_b}}, [], toolchain="upstream")
    table = compare.format_table([row], "md")  # must not raise
    assert "GS1(M=1024,N=1024,K=1024)" in table


def test_published_shape_cell_opaques_a_shape_id_outside_the_builtin_list():
    # This same mechanism's own boundary: a custom shape built from an
    # explicit dimension token (shapes.py's "custom-" convention) is not
    # on shape.id's allow list and must still never cross raw, the same
    # guarantee every other field with dims to print already has; dims
    # themselves are shown regardless, since shape.dims is
    # "keep" on its own and carries no user-chosen text.
    custom = rec("cublas", [1.0, 1.0, 1.0], run_id="run-iota")
    custom["shape"] = dict(custom["shape"], id="custom-7x7x7", dims={"M": 7, "N": 7, "K": 7})
    substitute_shape = re.compile(r"\bshape-id-[0-9a-f]+-\d+\b")

    table = compare.format_table(compare.summarize([custom])["rows"], "md")
    assert "custom-7x7x7" not in table
    assert substitute_shape.search(table)
    assert "M=7,N=7,K=7" in table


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
