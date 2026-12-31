"""Run identity (RFC #169 section 14): the Pod-label-safe id rule, the
ACCELBENCH_* environment variables, "which run_id a benchmark uses", and
origin resolution."""

import pytest

from conftest import load

ids = load("ids")


# -- validate_run_id -----------------------------------------------------

@pytest.mark.parametrize("value", ["a", "a1", "run-1", "run_1", "run.1", "a" * 63,
                                   "20261225T000000Z-abcdef"])
def test_valid_ids_pass(value):
    assert ids.validate_run_id(value) == value


@pytest.mark.parametrize("value", ["", "-abc", "abc-", "a/b", "a b", "a" * 64, None, 123, "_abc", ".abc"])
def test_invalid_ids_are_rejected(value):
    with pytest.raises(ids.RunIdentityError):
        ids.validate_run_id(value)


def test_a_trailing_newline_is_rejected():
    # Review finding 11: re.match only anchors the start of the pattern,
    # so "$" matched right before a trailing newline and "run-1\n" passed.
    with pytest.raises(ids.RunIdentityError):
        ids.validate_run_id("run-1\n")


def test_default_attempt_and_interleave_group_id_are_valid_and_unique():
    a, b = ids.default_attempt(), ids.default_attempt()
    assert a != b
    ids.validate_run_id(a)
    g, h = ids.new_interleave_group_id(), ids.new_interleave_group_id()
    assert g != h
    ids.validate_run_id(g)


def test_make_run_id_is_deterministic_given_now_and_token():
    import datetime

    now = datetime.datetime(2026, 12, 25, tzinfo=datetime.timezone.utc)
    assert ids.make_run_id(now, "abcdef") == "20261225T000000Z-abcdef"


# -- env_run_identity ------------------------------------------------------

def test_env_run_identity_reads_every_variable():
    env = {"ACCELBENCH_RUN_ID": "run-1", "ACCELBENCH_RUN_KIND": "bench", "ACCELBENCH_ATTEMPT": "att-1"}
    assert ids.env_run_identity(env) == {"run_id": "run-1", "run_kind": "bench", "attempt": "att-1"}


def test_env_run_identity_defaults_on_an_empty_environment():
    assert ids.env_run_identity({}) == {"run_id": None, "run_kind": None, "attempt": None}


def test_env_run_identity_does_not_read_replica_or_rank():
    # ACCELBENCH_REPLICA is read directly by cli.py's _finish_case_opts,
    # and RANK directly by rank_qualified_attempt; env_run_identity's own
    # copies of them had no caller and are gone.
    env = {"ACCELBENCH_REPLICA": "2", "RANK": "3"}
    assert "replica" not in ids.env_run_identity(env)
    assert "rank" not in ids.env_run_identity(env)


def test_env_run_identity_does_not_judge_a_mismatched_run_kind_alone():
    # No run_kind is given here; env_run_identity does not raise -- only a
    # caller that also knows whether --run-id was given (resolve_run_id)
    # decides that is an error.
    env = {"ACCELBENCH_RUN_ID": "run-1"}
    identity = ids.env_run_identity(env)
    assert identity["run_id"] == "run-1" and identity["run_kind"] is None


def test_env_run_identity_never_raises_even_on_a_malformed_run_id():
    # Review finding 1, round 2: this function used to validate run_id and
    # attempt unconditionally, so a caller that was never even going to use
    # the value (resolve_origin, when the inherited kind is not "workload")
    # still failed because of it. It now only *reads*; each caller
    # validates the one field it is about to return, at the point it
    # decides to return it (see resolve_run_id/resolve_origin below).
    identity = ids.env_run_identity({"ACCELBENCH_RUN_ID": "not/valid", "ACCELBENCH_ATTEMPT": "also/bad"})
    assert identity["run_id"] == "not/valid"
    assert identity["attempt"] == "also/bad"


# -- resolve_run_id: "Which run_id a benchmark uses" ------------------------

def test_cli_run_id_wins_over_everything():
    run_id, origin = ids.resolve_run_id("cli-run", environ={"ACCELBENCH_RUN_ID": "env-run",
                                                             "ACCELBENCH_RUN_KIND": "workload"})
    assert (run_id, origin) == ("cli-run", None)


def test_inherited_bench_run_id_is_used_directly():
    run_id, origin = ids.resolve_run_id(None, environ={"ACCELBENCH_RUN_ID": "env-run",
                                                        "ACCELBENCH_RUN_KIND": "bench"})
    assert (run_id, origin) == ("env-run", None)


def test_inherited_workload_run_id_becomes_the_origin_of_a_new_run():
    run_id, origin = ids.resolve_run_id(None, environ={"ACCELBENCH_RUN_ID": "workload-run",
                                                        "ACCELBENCH_RUN_KIND": "workload"})
    assert origin == "workload-run"
    assert run_id != "workload-run"
    ids.validate_run_id(run_id)


def test_no_run_id_anywhere_generates_one():
    run_id, origin = ids.resolve_run_id(None, environ={})
    assert origin is None
    ids.validate_run_id(run_id)


def test_run_id_without_a_valid_kind_is_an_error_unless_run_id_flag_given():
    with pytest.raises(ids.RunIdentityError):
        ids.resolve_run_id(None, environ={"ACCELBENCH_RUN_ID": "env-run", "ACCELBENCH_RUN_KIND": "bogus"})
    # --run-id makes the mismatched kind irrelevant.
    run_id, origin = ids.resolve_run_id("cli-run", environ={"ACCELBENCH_RUN_ID": "env-run",
                                                             "ACCELBENCH_RUN_KIND": "bogus"})
    assert (run_id, origin) == ("cli-run", None)


def test_run_id_flag_wins_even_when_the_environment_is_malformed():
    # Review finding 11: --run-id used to fail too, because
    # env_run_identity (which validates ACCELBENCH_RUN_ID) was called
    # unconditionally before cli_run_id was even looked at.
    run_id, origin = ids.resolve_run_id("good-run", environ={"ACCELBENCH_RUN_ID": "bad/id"})
    assert (run_id, origin) == ("good-run", None)


def test_multi_rank_needs_a_shared_id():
    with pytest.raises(ids.RunIdentityError):
        ids.resolve_run_id(None, environ={}, multi_rank=True)
    with pytest.raises(ids.RunIdentityError):
        # An inherited *workload* id does not count as a shared one.
        ids.resolve_run_id(None, environ={"ACCELBENCH_RUN_ID": "workload-run",
                                          "ACCELBENCH_RUN_KIND": "workload"}, multi_rank=True)
    # A shared bench id, or --run-id, both satisfy multi_rank.
    run_id, _ = ids.resolve_run_id(None, environ={"ACCELBENCH_RUN_ID": "bench-run",
                                                  "ACCELBENCH_RUN_KIND": "bench"}, multi_rank=True)
    assert run_id == "bench-run"
    run_id, _ = ids.resolve_run_id("cli-run", environ={}, multi_rank=True)
    assert run_id == "cli-run"


# -- resolve_origin ----------------------------------------------------

def test_origin_precedence_cli_then_suite_then_env_then_inherited():
    assert ids.resolve_origin(cli_origin="cli-origin", suite_origin="suite-origin",
                              environ={"ACCELBENCH_ORIGIN_RUN_ID": "env-origin"}) == ("cli-origin", None)
    assert ids.resolve_origin(suite_origin="suite-origin",
                              environ={"ACCELBENCH_ORIGIN_RUN_ID": "env-origin"}) == ("suite-origin", None)
    assert ids.resolve_origin(environ={"ACCELBENCH_ORIGIN_RUN_ID": "env-origin"}) == ("env-origin", None)
    assert ids.resolve_origin(environ={"ACCELBENCH_RUN_ID": "workload-run",
                                       "ACCELBENCH_RUN_KIND": "workload"}) == ("workload-run", None)


def test_origin_is_none_without_any_source():
    assert ids.resolve_origin(environ={}) == (None, None)


def test_cli_origin_is_an_error_for_more_than_one_case():
    # Review finding 3: the RFC's "the last source is ignored with a
    # warning, not an error" names the *last* source in the precedence
    # list (the inherited workload run_id), not every source; --origin
    # and ACCELBENCH_ORIGIN_RUN_ID raise instead.
    with pytest.raises(ids.RunIdentityError):
        ids.resolve_origin(cli_origin="cli-origin", environ={}, case_count=3)


def test_env_origin_is_an_error_for_more_than_one_case():
    with pytest.raises(ids.RunIdentityError):
        ids.resolve_origin(environ={"ACCELBENCH_ORIGIN_RUN_ID": "env-origin"}, case_count=3)


def test_suite_origin_is_kept_for_more_than_one_case():
    # The suite entry's own origin is per case already, so case_count
    # never applies to it (review finding 3).
    assert ids.resolve_origin(suite_origin="suite-origin", environ={}, case_count=3) == ("suite-origin", None)


def test_inherited_workload_origin_is_ignored_with_a_warning_for_more_than_one_case():
    origin, warning = ids.resolve_origin(
        environ={"ACCELBENCH_RUN_ID": "workload-run", "ACCELBENCH_RUN_KIND": "workload"}, case_count=3)
    assert origin is None
    assert "workload-run" not in (warning or "")
    assert "3 cases" in warning


def test_origin_value_is_validated():
    # Review finding 3: --origin "a/b" used to be accepted with no
    # format check at all.
    with pytest.raises(ids.RunIdentityError):
        ids.resolve_origin(cli_origin="a/b", environ={})


def test_bench_run_kind_does_not_supply_an_origin():
    # A bench-kind inherited id is this run's *own* id (resolve_run_id),
    # not an origin; resolve_origin only looks at a workload-kind one.
    assert ids.resolve_origin(environ={"ACCELBENCH_RUN_ID": "bench-run",
                                       "ACCELBENCH_RUN_KIND": "bench"}) == (None, None)


def test_resolve_origin_does_not_fail_on_a_malformed_run_id_it_will_never_use():
    # Review finding 1, round 2: resolve_origin used to call
    # env_run_identity unconditionally, which validated ACCELBENCH_RUN_ID
    # whether or not this call was ever going to return it as the origin.
    # Here the inherited kind is not "workload" (it is unset), so the
    # malformed id is never the origin and must not raise either.
    assert ids.resolve_origin(environ={"ACCELBENCH_RUN_ID": "bad/id"}) == (None, None)


# -- record_id / derived_record_id --------------------------------------

def test_record_id_shape():
    assert ids.record_id("run-1", 0, "att-1", 2) == "run-1/0/att-1/2"


def test_derived_record_id_is_record_id_zero():
    assert ids.derived_record_id("run-1", 0, "att-1") == ids.record_id("run-1", 0, "att-1", 0)


# -- derived_path (RFC #169 sections 7/8, CONTRACT item 4, review finding 16) --

def test_derived_path_uses_the_rfc_shape():
    assert ids.derived_path(0, "att-1", 2, "nsys-step-attribution", "1") == (
        "derived/0-att-1/2/nsys-step-attribution-1.json")


def test_derived_path_does_not_collide_across_extractor_versions():
    # The previous, wrong "<n>.<extractor>.json" path had no room for the
    # extractor's own version, so a corrected extractor silently replaced
    # the file write-once storage says it must never replace (section 7).
    v1 = ids.derived_path(0, "att-1", 0, "nsys-step-attribution", "1")
    v2 = ids.derived_path(0, "att-1", 0, "nsys-step-attribution", "2")
    assert v1 != v2


# -- round 3 review finding 10: actionable error text --------------------

def test_origin_cli_error_says_what_to_do_not_a_feature_that_does_not_exist():
    # "use the suite entry's own origin" pointed at a feature (suites)
    # this package does not implement yet.
    with pytest.raises(ids.RunIdentityError, match="run one shape and one --dist, or drop --origin"):
        ids.resolve_origin(cli_origin="o", environ={}, case_count=2)


def test_origin_env_error_says_unset_the_variable():
    with pytest.raises(ids.RunIdentityError, match="unset ACCELBENCH_ORIGIN_RUN_ID"):
        ids.resolve_origin(environ={"ACCELBENCH_ORIGIN_RUN_ID": "o"}, case_count=2)


def test_multi_rank_error_names_a_fix_that_actually_works():
    # ACCELBENCH_RUN_KIND=bench alone (with no ACCELBENCH_RUN_ID) still
    # fails -- the message must not suggest it alone fixes anything.
    with pytest.raises(ids.RunIdentityError, match=r"--run-id.*both ACCELBENCH_RUN_ID and "
                       r"ACCELBENCH_RUN_KIND=bench"):
        ids.resolve_run_id(None, environ={}, multi_rank=True)
    with pytest.raises(ids.RunIdentityError, match=r"--run-id.*both ACCELBENCH_RUN_ID and "
                       r"ACCELBENCH_RUN_KIND=bench"):
        ids.resolve_run_id(None, environ={"ACCELBENCH_RUN_ID": "w", "ACCELBENCH_RUN_KIND": "workload"},
                           multi_rank=True)


# -- round 3 review finding 13: record_id must not collide across ranks --

def test_rank_qualified_attempt_is_unchanged_without_rank():
    assert ids.rank_qualified_attempt("a1", environ={}) == "a1"


def test_rank_qualified_attempt_differs_by_rank():
    a0 = ids.rank_qualified_attempt("a1", environ={"RANK": "0"})
    a1 = ids.rank_qualified_attempt("a1", environ={"RANK": "1"})
    assert a0 != a1
    assert ids.validate_run_id(a0) == a0 and ids.validate_run_id(a1) == a1


def test_two_ranks_sharing_run_id_replica_and_attempt_no_longer_collide():
    # Round 3 finding 13: RANK=0 and RANK=1 sharing --run-id r and
    # ACCELBENCH_ATTEMPT=a1 both wrote r/0/a1/0 (n starts at 0 in each
    # rank's own process, independently).
    attempt0 = ids.rank_qualified_attempt("a1", environ={"RANK": "0"})
    attempt1 = ids.rank_qualified_attempt("a1", environ={"RANK": "1"})
    assert ids.record_id("r", 0, attempt0, 0) != ids.record_id("r", 0, attempt1, 0)
