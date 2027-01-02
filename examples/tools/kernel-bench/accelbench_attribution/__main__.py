"""``python -m accelbench_attribution attribute ...``: the CLI entry point
of both extractors (RFC #169 section 14). Writes one
``accelbench/derived/v1alpha1`` file into the run directory layout of
RFC #169 sections 7/8 per source read (nsys: one file; cpu: one file per
``--perf``/``--pyspy`` given -- see ``cpu_attribution.py``'s module
docstring): ``<out-dir>/derived/<replica>-<attempt>/<n>/
<extractor>-<extractor_version>.json`` (``kernel_bench.ids.derived_path``).

    python -m accelbench_attribution attribute --extractor nsys \\
        --run-id RUN --attempt ATTEMPT --out-dir RUN_DIR --sqlite profile.sqlite \\
        --report profile.nsys-rep

    # nsys, with the optional per-step paged-attention histogram and
    # once-per-run attention config (Issue #184 and its own follow-up): a
    # _vllm_fa2_C::varlen_fwd kernel's case_suggestion then uses the real
    # per-step query/KV lengths instead of case_suggestion_unavailable, and
    # real kv_heads/sliding_window instead of a guess, whenever the same
    # file also has a recorded config that agrees with that call's own
    # shape. Repeat --paged-attention-steps once per rank in a multi-rank
    # capture.
    python -m accelbench_attribution attribute --extractor nsys \\
        --run-id RUN --attempt ATTEMPT --out-dir RUN_DIR --sqlite profile.sqlite \\
        --report profile.nsys-rep --paged-attention-steps paged-attention-rank0.jsonl

    python -m accelbench_attribution attribute --extractor cpu \\
        --run-id RUN --out-dir RUN_DIR --steps steps-rank0.jsonl \\
        --perf perf.script --pyspy pyspy.chrometrace.json \\
        --pyspy-sidecar pyspy.sidecar.json

``--attempt`` is required for ``nsys`` (there is no step file to read
it from); ``--replica`` is optional there too, defaulting to ``"0"``.
Both are optional for ``cpu`` (read from ``--steps``'s own first
interval line when not given).

``--extractor cpu`` stamps every derived file's own ``data`` with this
rank's ``rank``/``pid`` (both read from ``--steps``'s own first interval
line, not from ``--pid`` above, which filters samples and can differ):
every rank sharing one ``--replica``/``--attempt`` resolves to the same
``record_id`` (RFC #169 section 8), so without these fields two ranks'
CPU derived files would be indistinguishable by that field alone. For
the same reason, ``--extractor cpu`` refuses outright when
``derived/<replica>-<attempt>/`` already holds a CPU derived file for a
*different* rank than this run's own -- give each rank its own
``--out-dir`` (or ``--replica``/``--attempt``) rather than sharing one
``derived/`` tree across ranks.

stdout prints exactly one line per derived file written: the path
(``derived.derived_path``) -- this is the stable, scriptable contract,
unchanged by the rest of this paragraph. A short, human-readable summary
(per-interval wall/kernel/gap/calls or sampled time, the top kernels or
CPU frames, and -- for ``nsys``, when one was found -- a ready-to-run
``kernel_bench bench`` command built from the highest-time kernel that
has a ``case_suggestion``) goes to stderr after it, for the person
running this interactively; pass ``--no-summary`` to suppress it. See
``summary.py`` for the renderer and ``accelbench_attribution/README.md``
for how to read the derived JSON file itself (the summary is a view of
the same data, not a replacement for it).

Exit status: 0 on success, 1 when the extractor itself refuses the input
(for example an aggregated profile format, a capture with no NVTX
tracing, a missing or unreadable input file, or a malformed one), 2 for
invalid arguments (including an invalid ``--run-id``, ``--replica`` or
``--attempt``).
"""

import argparse
import json
import sqlite3
import sys

from accelbench_step.nvtx_names import PAGED_ATTENTION_STEP_KIND_CONFIG, PAGED_ATTENTION_STEP_KIND_HISTOGRAM
from accelbench_step.paged_attention import ATTENTION_CONFIG_FIELDS
from kernel_bench import ids as kb_ids

from . import cpu_attribution, derived, nsys_attribution, summary
from .stepfiles import IntervalIndex, StepFileError, read_paged_attention_step_file, read_step_file

EXIT_OK, EXIT_REFUSED, EXIT_ARGS = 0, 1, 2


def _parser():
    p = argparse.ArgumentParser(prog="accelbench_attribution", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("attribute", help="attribute kernels (nsys) or CPU samples (cpu) to steps/phases")
    a.add_argument("--extractor", choices=("nsys", "cpu"), required=True)
    a.add_argument("--run-id", required=True)
    # No default, mirroring --attempt below: ``None`` means "not given on
    # the command line" and is distinguishable from an explicit "0", so
    # --extractor cpu can read the real value from --steps's own step
    # file the same way it already does for --attempt, and --extractor
    # nsys (which has no step file to read it from) still defaults to
    # "0" -- see main().
    a.add_argument("--replica", default=None)
    # No default: accelbench_step's own helper does not default an
    # unset ACCELBENCH_ATTEMPT to the literal "0" (it is a random
    # per-process id instead, since two unrelated runs both left at "0"
    # would otherwise collide), so this CLI defaulting to "0" on its own
    # would silently pair a derived file with the wrong attempt's
    # directory. `--extractor cpu` takes its real value from --steps's
    # own step file when this is left unset; `--extractor nsys` has no
    # step file to read it from and must be given one explicitly -- see
    # main()/_run_nsys.
    a.add_argument("--attempt", default=None)
    a.add_argument("--out-dir", required=True, help="the run directory (holds derived/ next to it)")
    a.add_argument("--n", type=int, default=None, help="default: the next unused derived file number")
    a.add_argument("--sqlite", help="nsys: the `nsys export --type sqlite` database")
    a.add_argument("--steps", help="cpu: one rank's steps-rank<rank>.jsonl")
    a.add_argument("--paged-attention-steps", action="append", default=None,
                    help="nsys only (Issue #184): one rank's paged-attention-rank<rank>.jsonl "
                         "(accelbench_step.paged_attention), repeatable for more than one rank in "
                         "one capture. Lets a _vllm_fa2_C::varlen_fwd-named kernel's "
                         "case_suggestion use the real per-step query/KV length histogram instead "
                         "of case_suggestion_unavailable, and, when the same file also has a "
                         "recorded attention config (ACCELBENCH_PAGED_ATTENTION_HOOK=1's own "
                         "once-per-run config line), real kv_heads/sliding_window instead of "
                         "guessed ones; every other kernel is unaffected. Optional -- omit it to "
                         "keep the previous, shapes-only behaviour")
    a.add_argument("--perf", help="cpu: perf script output (perf record -e task-clock -k "
                                   "CLOCK_MONOTONIC; perf script -F "
                                   "comm,pid,tid,time,period,event,ip,sym,dso)")
    a.add_argument("--pid", type=int, default=None,
                    help="cpu/perf: filter samples to this process id (default: the step file's "
                         "own pid, from its first interval line). nsys: scope the derived file to "
                         "this one process out of a capture that may hold several; required when "
                         "the capture has accelbench ranges for more than one process (refused, "
                         "naming the pids found, if omitted); a pid this capture has no accelbench "
                         "ranges for is refused, not silently ignored")
    a.add_argument("--include-other-processes", action="store_true",
                    help="cpu/perf only: do not filter perf samples by process id")
    a.add_argument("--perf-frequency", type=float, default=None,
                    help="cpu/perf only: a fixed sampling frequency in Hz, used as every kept "
                         "sample's own period (1/frequency seconds) when the perf script input "
                         "has no `period` field at all; without this, a `--perf` input recorded "
                         "with a column list that drops `period` is refused rather than silently "
                         "estimating CPU time from a mean gap between samples")
    a.add_argument("--pyspy", help="cpu: py-spy record --format chrometrace JSON")
    a.add_argument("--pyspy-sidecar", help="cpu: the capture-start sidecar for --pyspy (required with it)")
    a.add_argument("--report", help="the artifact this extractor read, for the derived file's sha256 "
                                     "(nsys: required, the .nsys-rep; cpu: defaults to --perf/--pyspy "
                                     "itself, one per source)")
    a.add_argument("--no-summary", action="store_true",
                    help="do not print the human-readable summary to stderr after writing the "
                         "derived file; stdout (the path written) is unaffected either way")
    return p


def _validate_id(value, p):
    try:
        kb_ids.validate_run_id(value)
    except kb_ids.RunIdentityError as e:
        p.error(str(e))


def _validate_ids(opts, p):
    _validate_id(opts.run_id, p)
    if opts.replica is not None:  # None (unset) is resolved -- and then re-validated -- in main()
        _validate_id(opts.replica, p)
    if opts.attempt is not None:  # None (unset) is resolved -- and then re-validated -- in main()
        _validate_id(opts.attempt, p)


def _paged_attention_histograms(paths):
    """``{(pid, step): (num_sequences, q_lens_histogram,
    kv_lens_histogram)}`` merged from every ``"kind": "histogram"`` row
    across every ``--paged-attention-steps`` path given (one file per
    rank; a capture with several ranks repeats the flag once per rank's
    own file; each file's own ``"kind": "config"`` row, if it has one, is
    skipped here -- see ``_paged_attention_configs`` below for that one).
    ``None``/empty when no such path was given, matching
    ``nsys_attribution.attribute``'s own default.

    Two different ranks' files naming the same ``(pid, step)`` -- which
    should never happen, since ``pid`` is each rank's own real OS pid --
    is refused rather than silently letting the later file's row win:
    that would hide a real identity mix-up (the same file passed twice,
    or two ranks that, implausibly, shared a pid) behind an ordinary-
    looking result."""
    if not paths:
        return None
    out = {}
    for path in paths:
        for row in read_paged_attention_step_file(path):
            if row.get("kind") != PAGED_ATTENTION_STEP_KIND_HISTOGRAM:
                continue
            key = (row.get("pid"), row.get("step"))
            if key in out:
                raise StepFileError(
                    f"--paged-attention-steps {path!r}: (pid, step) {key!r} was already seen in "
                    "another --paged-attention-steps file; each rank's own pid is expected to be "
                    "unique within one capture, so this looks like the same file given twice or "
                    "two ranks that unexpectedly shared a pid")
            out[key] = (row.get("num_sequences"), row.get("q_lens_histogram"), row.get("kv_lens_histogram"))
    return out


def _paged_attention_configs(paths):
    """``{pid: {"q_heads", "kv_heads", "head_dim", "block_size",
    "kv_cache_dtype", "sliding_window"}}`` merged from every
    ``"kind": "config"`` row across the same ``--paged-attention-steps``
    paths ``_paged_attention_histograms`` above reads (each file's own
    ``"kind": "histogram"`` rows, if any, are skipped here). A rank whose
    own file has no ``"kind": "config"`` row at all -- it was never run
    with ``ACCELBENCH_PAGED_ATTENTION_HOOK=1`` at all, or it was, but no
    step ever reached the point where ``accelbench_step.paged_attention.
    paged_attention_config`` gets called -- simply gets no entry.
    ``None``/empty when no such path was given, matching
    ``nsys_attribution.attribute``'s own default.

    Two files naming a config for the same ``pid`` is refused the same
    way, and for the same reason, ``_paged_attention_histograms`` already
    refuses two files naming the same ``(pid, step)``:
    ``PagedAttentionStepWriter.write_config_once`` writes this line at
    most once per writer, so a second one for a ``pid`` already seen
    looks like the same file given twice or two ranks that unexpectedly
    shared a pid, not a legitimate update to trust over the first."""
    if not paths:
        return None
    out = {}
    for path in paths:
        for row in read_paged_attention_step_file(path):
            if row.get("kind") != PAGED_ATTENTION_STEP_KIND_CONFIG:
                continue
            pid = row.get("pid")
            if pid in out:
                raise StepFileError(
                    f"--paged-attention-steps {path!r}: pid {pid!r} already has a recorded attention "
                    "config from another --paged-attention-steps file; accelbench_step."
                    "paged_attention writes this line at most once per writer, so a second one for "
                    "the same pid looks like the same file given twice or two ranks that "
                    "unexpectedly shared a pid")
            out[pid] = {field: row.get(field) for field in ATTENTION_CONFIG_FIELDS}
    return out


def _run_nsys(opts, p):
    if not opts.report:
        p.error("--extractor nsys needs --report (the .nsys-rep this --sqlite export came from; "
                "without it, the derived file's sha256 would silently name the SQLite export "
                "instead of the report named in the record's artifacts[])")
    paged_attention_histograms = _paged_attention_histograms(opts.paged_attention_steps)
    paged_attention_configs = _paged_attention_configs(opts.paged_attention_steps)
    conn = sqlite3.connect(f"file:{opts.sqlite}?mode=ro", uri=True)
    try:
        data = nsys_attribution.attribute(conn, pid=opts.pid, paged_attention_histograms=paged_attention_histograms,
                                           paged_attention_configs=paged_attention_configs)
    finally:
        conn.close()
    report_sha256 = derived.sha256_of_file(opts.report)
    yield data, nsys_attribution.DETAILS_SCHEMA, nsys_attribution.EXTRACTOR, nsys_attribution.EXTRACTOR_VERSION, \
        report_sha256


def _reconcile_cpu_identity(opts, p):
    """Fill in ``--replica``/``--attempt`` from the step file's own first
    interval line when either was not given on the command line, and
    refuse when an explicitly-given ``--run-id``/``--replica``/
    ``--attempt`` disagrees with what the step file itself already
    recorded: ``accelbench_step``'s own ``--attempt`` default is a
    random per-process id, not a value this CLI could guess on its
    behalf, and ``--replica`` has the same problem by a different route
    -- a CLI default of the literal ``"0"`` would be indistinguishable
    from a caller who explicitly asked for replica 0, so a rank actually
    running as replica 1, 2, ... that simply did not pass ``--replica``
    would be silently paired with replica 0's directory instead of its
    own. Pairing a profile with the wrong rank's step file, or a stale
    ``--replica``/``--attempt``,
    must be a loud error, not a silent default neither side actually
    used). Raises ``StepFileError`` (caught by ``main``'s own
    ``try``, alongside every other "this input could not be used"
    failure) when ``--steps`` cannot be read or parsed, or holds only
    the ``clock_pair`` line: a step file with no interval lines yet has
    no recorded identity to check ``--run-id`` (or ``--replica``/
    ``--attempt``) against at all, so silently skipping that check,
    rather than refusing outright, would let a stale or mistyped
    ``--run-id`` through unnoticed."""
    _, intervals = read_step_file(opts.steps)
    if not intervals:
        raise StepFileError(
            f"{opts.steps!r} has no step/phase interval lines yet (only the clock_pair line); "
            "there is no recorded identity to check --run-id against, and nothing for "
            "cpu-step-attribution to attribute against -- run at least one step()/phase() in "
            "the profiled workload before attributing its capture")
    recorded_run_id = intervals[0]["run_id"]
    recorded_replica = str(intervals[0]["replica"])
    recorded_attempt = str(intervals[0]["attempt"])
    if opts.run_id != recorded_run_id:
        p.error(f"--run-id {opts.run_id!r} does not match this step file's own run_id "
                f"{recorded_run_id!r} (--steps {opts.steps!r})")
    if opts.replica is not None and opts.replica != recorded_replica:
        p.error(f"--replica {opts.replica!r} does not match this step file's own replica "
                f"{recorded_replica!r} (--steps {opts.steps!r})")
    if opts.attempt is not None and opts.attempt != recorded_attempt:
        p.error(f"--attempt {opts.attempt!r} does not match this step file's own attempt "
                f"{recorded_attempt!r} (--steps {opts.steps!r})")
    opts.replica = recorded_replica
    opts.attempt = recorded_attempt


def _run_cpu(opts, p):
    if not opts.perf and not opts.pyspy:
        p.error("--extractor cpu needs at least one of --perf or --pyspy")
    if opts.pyspy and not opts.pyspy_sidecar:
        p.error("--pyspy needs --pyspy-sidecar")
    if opts.report and opts.perf and opts.pyspy:
        p.error("--report is ambiguous with both --perf and --pyspy: it would stamp both derived "
                "files' sha256 with this one artifact's hash, even though they are two different "
                "sources; drop --report and let each source default to hashing itself, or run "
                "--perf and --pyspy as two separate invocations of this command, each with its "
                "own --report")
    _, intervals = read_step_file(opts.steps)
    index = IntervalIndex(intervals)
    # This rank's own identity, from the step file's first interval line
    # -- not the `--pid` *filter* value below, which can be a caller-
    # given override or `None` under `--include-other-processes`, either
    # of which would say nothing true about which rank actually wrote
    # this step file. Stamped into every CPU derived file's own `data`
    # below so two ranks sharing one `--replica`/`--attempt` (RFC #169
    # section 8: both resolve to the same `record_id`) can still be told
    # apart by a reader, which `record_id` alone cannot do for them.
    rank = intervals[0].get("rank") if intervals else None
    profiled_pid = intervals[0].get("pid") if intervals else None
    derived.refuse_cross_rank_cpu_collision(opts.out_dir, opts.replica, opts.attempt, rank)
    if opts.perf:
        pid = opts.pid
        if pid is None and not opts.include_other_processes and intervals:
            pid = intervals[0].get("pid")
        with open(opts.perf, encoding="utf-8") as f:
            samples = cpu_attribution.parse_perf_script(f.read())
        default_period_ns = round(1e9 / opts.perf_frequency) if opts.perf_frequency else None
        data = cpu_attribution.attribute_perf(
            index, samples, pid=None if opts.include_other_processes else pid,
            default_period_ns=default_period_ns)
        data["rank"], data["pid"] = rank, profiled_pid
        report_path = opts.report or opts.perf
        yield data, cpu_attribution.DETAILS_SCHEMA, cpu_attribution.EXTRACTOR, cpu_attribution.EXTRACTOR_VERSION, \
            derived.sha256_of_file(report_path)
    if opts.pyspy:
        with open(opts.pyspy_sidecar, encoding="utf-8") as f:
            capture_start_ns, uncertainty_ns = cpu_attribution.read_pyspy_sidecar(json.load(f))
        with open(opts.pyspy, encoding="utf-8") as f:
            pyspy_text = f.read()
        try:
            pyspy_obj = json.loads(pyspy_text)
        except ValueError as e:
            # A non-JSON --pyspy input (a flame graph, a folded-stack
            # text file, ...) must get the same kind of specific,
            # named-format error --perf's own parse_perf_script already
            # gives for its own aggregated formats, not json.load's raw
            # decode error escaping through main()'s generic "a required
            # input could not be read" handler below.
            raise cpu_attribution.AggregatedFormatError(
                f"--pyspy {opts.pyspy!r} is not valid JSON ({e}); `py-spy record --format "
                "chrometrace` output is required, not an aggregated flame graph or another "
                "py-spy output format") from e
        spans = cpu_attribution.parse_pyspy_chrometrace(pyspy_obj, capture_start_ns)
        data = cpu_attribution.attribute_pyspy(index, spans, uncertainty_ns=uncertainty_ns)
        data["rank"], data["pid"] = rank, profiled_pid
        report_path = opts.report or opts.pyspy
        yield data, cpu_attribution.DETAILS_SCHEMA, cpu_attribution.EXTRACTOR, cpu_attribution.EXTRACTOR_VERSION, \
            derived.sha256_of_file(report_path)


def main(argv=None):
    p = _parser()
    opts = p.parse_args(list(sys.argv[1:] if argv is None else argv))
    _validate_ids(opts, p)
    if opts.extractor == "nsys" and not opts.sqlite:
        p.error("--extractor nsys needs --sqlite")
    if opts.extractor == "cpu" and not opts.steps:
        p.error("--extractor cpu needs --steps")
    if opts.extractor == "cpu" and opts.paged_attention_steps:
        p.error("--paged-attention-steps is nsys-only (Issue #184): --extractor cpu attributes "
                "sampled CPU time, which has no case_suggestion for this to improve")
    if opts.extractor == "nsys" and opts.attempt is None:
        p.error("--extractor nsys needs --attempt explicitly: unlike --extractor cpu, it has no "
                "step file to read the run's own attempt from, and accelbench_step's own "
                "--attempt default is a random per-process id, not a value this CLI could "
                "guess on nsys's behalf")
    if opts.extractor == "nsys" and opts.replica is None:
        opts.replica = "0"  # nsys has no step file to read it from; "0" is a plain, unsurprising default
    try:
        # --steps is read here too (inside _reconcile_cpu_identity), not
        # only inside _run_cpu below: this call runs inside the same try
        # as every other read, so a missing or malformed --steps file
        # (StepFileError/OSError) gets the same "required input could
        # not be read" message and exit code as every other bad input,
        # rather than escaping as a raw traceback.
        if opts.extractor == "cpu":
            _reconcile_cpu_identity(opts, p)
        _validate_id(opts.replica, p)
        _validate_id(opts.attempt, p)
        record_id = kb_ids.derived_record_id(opts.run_id, opts.replica, opts.attempt)
        results = list(_run_nsys(opts, p) if opts.extractor == "nsys" else _run_cpu(opts, p))
    except (nsys_attribution.NsysAttributionError, cpu_attribution.AggregatedFormatError,
            cpu_attribution.MissingSamplePeriodError, cpu_attribution.UnsupportedPerfEventError,
            derived.RankCollisionError) as e:
        print(f"{opts.extractor}-step-attribution: {e}", file=sys.stderr)
        return EXIT_REFUSED
    except StepFileError as e:
        # --extractor cpu's own StepFileError always comes from --steps
        # (the only step file it reads); --extractor nsys has no --steps
        # at all, only --paged-attention-steps (Issue #184), whose own
        # message (_paged_attention_histograms, above) already names the
        # offending path itself, so it needs no extra "--steps:" prefix
        # that would misname the flag that actually failed.
        prefix = "--steps: " if opts.extractor == "cpu" else ""
        print(f"{opts.extractor}-step-attribution: {prefix}{e}", file=sys.stderr)
        return EXIT_REFUSED
    except ValueError as e:
        # A bad --pyspy-sidecar (wrong schema, cpu_attribution.
        # read_pyspy_sidecar's own ValueError) or malformed JSON in
        # --perf/--pyspy/--pyspy-sidecar would otherwise escape as a raw
        # traceback instead of a message naming which input and why.
        print(f"{opts.extractor}-step-attribution: a required input could not be read: {e}", file=sys.stderr)
        return EXIT_REFUSED
    except OSError as e:
        # A missing or unreadable --sqlite/--steps/--perf/--pyspy/
        # --pyspy-sidecar/--report file.
        print(f"{opts.extractor}-step-attribution: could not open a required input: {e}", file=sys.stderr)
        return EXIT_REFUSED
    except sqlite3.Error as e:
        # --sqlite named a file that is not a readable SQLite database at
        # all (for example the .nsys-rep report itself, passed by
        # mistake instead of the `nsys export --type sqlite` output).
        print(f"{opts.extractor}-step-attribution: --sqlite is not readable as a SQLite database "
              f"(did you pass the .nsys-rep report instead of its `nsys export --type sqlite` "
              f"output?): {e}", file=sys.stderr)
        return EXIT_REFUSED

    if opts.n is not None and len(results) > 1:
        p.error("--n names one file; --extractor cpu with both --perf and --pyspy writes one file "
                "per source, so --n cannot be given with both (let each pick its own next number)")

    for data, details_schema, extractor, version, report_sha256 in results:
        env = derived.envelope(record_id=record_id, report_sha256=report_sha256, extractor=extractor,
                                extractor_version=version, details_schema=details_schema, data=data)
        if opts.n is not None:
            # The caller asked for this exact n; a collision here is the
            # caller's own mistake (rerunning the same --n by hand, or a
            # genuine two-writer bug) and must fail loudly, not retry
            # under a different n the caller never asked for.
            out_path = derived.derived_path(opts.out_dir, opts.replica, opts.attempt, opts.n, extractor, version)
            derived.write(out_path, env)
        else:
            # derived.next_n and derived.write are two separate steps:
            # picking "the smallest n with no existing directory yet"
            # and then creating that directory's file leaves a window
            # where two concurrent invocations (same --replica/
            # --attempt/extractor/extractor_version) can both pick the
            # same n. derived.write's own exclusive link() still keeps
            # each file write-once -- the loser must not overwrite the
            # winner -- so retrying with the next n instead of raising
            # straight out of a default (not caller-chosen) pick is
            # safe: it can only ever land on an n nothing has used.
            for retry in range(1000):
                n = derived.next_n(opts.out_dir, opts.replica, opts.attempt)
                out_path = derived.derived_path(opts.out_dir, opts.replica, opts.attempt, n, extractor, version)
                try:
                    derived.write(out_path, env)
                    break
                except FileExistsError:
                    if retry == 999:
                        raise
        print(out_path)
        if not opts.no_summary:
            # To stderr, not stdout: a caller that parses this command's
            # stdout for the path it wrote (the documented contract --
            # see this module's own docstring and accelbench_attribution/
            # README.md) must keep seeing exactly that and nothing else;
            # the summary goes to stderr because it is for the person
            # running it interactively, who sees both streams.
            print(summary.render_summary(data), file=sys.stderr)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
