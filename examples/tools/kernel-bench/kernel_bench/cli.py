"""Command line: ``python -m kernel_bench MODE ...``.

Modes:
  bench    time implementations of one op, interleaved on one GPU
  tune     run each implementation's own autotuner and record its choice
  profile  one (implementation, shape) under Nsight Systems or Nsight Compute
  compare  compare the records of one or more runs (--comparison ratios/per-group/absolute)
  list     shape tables and implementations

Exit status: 0 when every record of the run has no error, 1 when at least
one has an error or a failed accuracy check (the records say which and
why), or when no record was written, 2 for invalid arguments (including an
unknown implementation name).
"""

import argparse
import json
import os
import sys

from . import ids, record, shapes, suites
from .inputs import DEFAULT as DEFAULT_DIST
from .inputs import parse_distribution


def _add_case_args(p, mode):
    p.add_argument("--op", choices=shapes.OPS, required=True)
    p.add_argument("--backend", default="cuda",
                   help="which backend.Backend runs this case (RFC #169 section 3); the built-in cuda "
                        "(default), or any name registered through the accelbench.backends entry point "
                        "group -- not a fixed choice list, since that set is open")
    p.add_argument("--impl", default=None,
                   help="comma-separated implementations (default: every one available here"
                        + (", that has an autotuner)" if mode == "tune" else ")"))
    p.add_argument("--shapes", default="paper" if mode != "profile" else None, required=mode == "profile",
                   help="table names (paper, extra, smoke, all), row IDs or MxNxK / BxHxSxD, comma-separated"
                        + ("; exactly one shape" if mode == "profile" else " (default: paper)"))
    p.add_argument("--dtype", choices=("bf16", "fp16"), default="bf16")
    p.add_argument("--dist", action="append", default=None,
                   help="input distribution: normal[:STD|:MEAN,STD] (default normal), uniform[:LO,HI], "
                        "int[:LO,HI], zeros; repeat to run every shape with each"
                        + ("" if mode != "profile" else " (profile: once)"))
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--layout", choices=("nk", "kn"), default="nk",
                   help="GEMM: B stored as N x K (nk, default) or K x N (kn) row-major; A is M x K row-major")
    p.add_argument("--attn-layout", choices=("bshd", "bhsd"), default="bshd",
                   help="attention: Q, K, V stored as B x S x H x D (default) or B x H x S x D")
    p.add_argument("--phase", choices=shapes.PHASES, default="fwd",
                   help="attention rows outside the paper table: forward or backward")
    p.add_argument("--mask", choices=("noncausal", "causal"), default="noncausal",
                   help="attention rows outside the paper table: causal mask or none")
    p.add_argument("--rounds", type=int, default=None,
                   help="interleaved rounds (default 15; 3 for profile with nsys, 1 with ncu)")
    p.add_argument("--warmup", type=int, default=10, help="untimed calls per implementation before the rounds")
    p.add_argument("--launches", type=int, default=None,
                   help="back-to-back calls per measurement (default: as many as take --target-ms)")
    p.add_argument("--target-ms", type=float, default=20.0)
    p.add_argument("--timer", default=None,
                   help="the backend's own timer method (default: the chosen backend's own "
                        "default_timer); not a fixed choice list here, checked against the "
                        "resolved backend's timer_methods once --backend is known")
    p.add_argument("--accuracy", choices=("fp64", "off"), default="fp64")
    p.add_argument("--no-clock-samples", dest="clock_samples", action="store_false",
                   help="do not poll the SM clock with nvidia-smi while the rounds run")
    p.add_argument("--run-id", default=None,
                   help="which run_id this process uses (RFC #169 section 14); default: an inherited "
                        "ACCELBENCH_RUN_ID of kind bench, else a new ID from the UTC time and random digits")
    p.add_argument("--origin", default=None,
                   help="the run_id this case was measured to improve (RFC #169 section 4); default: "
                        "ACCELBENCH_ORIGIN_RUN_ID, else an inherited ACCELBENCH_RUN_ID of kind workload; "
                        "accepted only when this invocation measures exactly one case")
    p.add_argument("--attempt", default=None,
                   help="this process's attempt id (RFC #169 section 7); default: ACCELBENCH_ATTEMPT, "
                        "else a random id made once at process start")
    p.add_argument("--replica", type=int, default=None, help="default: $JOB_COMPLETION_INDEX when set")
    p.add_argument("--out", default=None, help="append records to this JSONL file (they also go to stdout)")
    p.add_argument("--no-stdout", action="store_true", help="do not print records to stdout")
    p.add_argument("--profile-capture", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--record-mode", choices=record.MODES, default=None, help=argparse.SUPPRESS)
    if mode == "tune":
        p.add_argument("--save-tuned-configs", default=None, metavar="DIR",
                       help="write the chosen config of every autotuned, error-free, non-skipped, "
                            "default-distribution record into DIR as a per-device JSON store "
                            "(see README, 'Reusing a tuned configuration')")
    if mode == "bench":
        p.add_argument("--use-tuned-configs", default=None, metavar="DIR",
                       help="load a config from DIR's per-device JSON store for this device, shape, "
                            "dtype and layout instead of autotuning; falls back to autotuning when the "
                            "store has no matching entry (config.cache.hit: false in the record)")
        p.add_argument("--allow-triton-disk-cache", action="store_true",
                       help="for a tunable implementation not served by --use-tuned-configs, let "
                            "Triton's own on-disk autotune cache (TRITON_CACHE_AUTOTUNING, "
                            "TRITON_CACHE_DIR) serve this case instead of forcing a fresh autotune")
    if mode == "profile":
        p.add_argument("--profiler", choices=("nsys", "ncu"), default="nsys",
                       help="nsys (default) or ncu (needs GPU performance counters, see README.md)")
        p.add_argument("--out-dir", default=".", help="where the report and the records go")
        p.add_argument("--ncu-set", default="basic", help="ncu --set (default basic)")
        p.add_argument("--ncu-launch-count", type=int, default=10, help="ncu --launch-count (default 10)")


def parser():
    p = argparse.ArgumentParser(prog="kernel-bench", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="mode", required=True)
    for mode, text in (("bench", "time implementations interleaved on one GPU"),
                       ("tune", "run each implementation's autotuner and record the chosen config"),
                       ("profile", "one implementation and shape under nsys or ncu")):
        _add_case_args(sub.add_parser(mode, help=text), mode)
    c = sub.add_parser("compare", help="compare records of one or more runs")
    c.add_argument("files", nargs="+", help="JSONL files or saved container logs")
    # "b1"/"a"/"b2" (RFC #169 section 4's own names for these three
    # comparisons) mean nothing without the RFC open next to the
    # terminal. These flag values are still exactly the RFC's (B1), (A)
    # and (B2) underneath (``kernel_bench.compare.summarize``,
    # ``compare_a``, ``compare_b2``); only the CLI's own spelling of them
    # is different.
    c.add_argument("--comparison", choices=("ratios", "per-group", "absolute"), default="ratios",
                   help="ratios (default; RFC (B1): per-group ratios placed side by side, including other "
                        "replicas, GPUs and runs), per-group (RFC (A): one interleave group's own "
                        "per-round ratios, not yet pooled across replicas/runs), absolute (RFC (B2): "
                        "absolute times and TFLOPS across groups, needs no baseline, the strictest)")
    c.add_argument("--baseline", default=None,
                   help="default per accelerator type (nvidia-gpu: cublas for gemm, sdpa-cudnn for "
                        "attention). With --comparison ratios, another accelerator type with no default "
                        "and no --baseline given is a hard error. With per-group, the same case is only "
                        "a warning -- that one group is left out of the table, every other group is "
                        "still compared. With absolute, --baseline is never required; it is only "
                        "informational display, since every implementation's own number is reported "
                        "either way: ratios and per-group do not require it the same way")
    c.add_argument("--include-profile", action="store_true",
                   help="also compare records of profile mode (timed under a profiler; left out by default)")
    c.add_argument("--json", action="store_true",
                   help="print the rows as JSON lines (errors and warnings go to standard error)")
    ls = sub.add_parser("list", help="shape tables and implementations")
    ls.add_argument("--op", choices=shapes.OPS, default=None)
    ls.add_argument("--backend", default="cuda", help="list this backend's implementations (default: cuda)")
    m = sub.add_parser("migrate", help="convert kernel-bench/v1 (#168) records to accelbench/v1alpha1")
    m.add_argument("files", nargs="+", help="kernel-bench/v1 JSONL files or saved container logs")
    m.add_argument("--out", required=True,
                  help="accelbench/v1alpha1 JSONL file to create (fails if it already exists -- migrate "
                       "never appends, since a second run would assign new, unrelated interleave group "
                       "ids; pass every input file to one run instead)")
    m.add_argument("--attempt", default=None,
                   help="default: one random attempt id shared by every record of this migration run")
    return p


def _finish_case_opts(p, opts):
    opts.dists = opts.dist or [DEFAULT_DIST]
    try:
        for dist in opts.dists:
            parse_distribution(dist)
        opts.shapes = shapes.resolve(opts.op, opts.shapes, opts.phase, opts.mask == "causal")
    except ValueError as e:
        p.error(str(e))
    opts.shape_token = None
    opts.impls = [n.strip() for n in opts.impl.split(",") if n.strip()] if opts.impl else None
    from . import backend as backend_mod

    try:
        opts.backend_obj = backend_mod.get_backend(opts.backend)
    except backend_mod.BackendNotFound as e:
        p.error(str(e))
    for name in opts.impls or ():
        try:
            opts.backend_obj.by_name(opts.op, name)
        except KeyError as e:
            p.error(e.args[0])
    # --timer is checked, and defaulted, against the resolved backend's
    # own declaration -- never a fixed argparse choice list of one
    # backend's own method names -- so a second backend with different
    # (or differently named) timer methods is reachable through this
    # flag too.
    if opts.timer is None:
        opts.timer = opts.backend_obj.default_timer
        # ``default_timer`` must not be trusted unconditionally: an empty
        # or otherwise invalid one (``Backend.__post_init__`` rejects it
        # at construction for any backend that declares timer_methods at
        # all, but a degenerate backend with none still reaches here)
        # would otherwise reach ctx.backend.timer("") deep inside
        # run_case, outside any try the caller could give a clean record
        # from.
        if opts.timer not in opts.backend_obj.timer_methods:
            p.error(f"backend {opts.backend!r} has no usable default timer method "
                    f"(default_timer={opts.timer!r}, timer_methods={opts.backend_obj.timer_methods!r})")
    elif opts.timer not in opts.backend_obj.timer_methods:
        p.error(f"--timer {opts.timer!r} is not one of this backend's timer_methods "
                f"{opts.backend_obj.timer_methods!r}")
    if opts.mode == "profile":
        if not opts.backend_obj.supports_profiling:
            p.error(f"profile mode needs a backend with profiling support; {opts.backend!r} has none")
        if not opts.impls or len(opts.impls) != 1:
            p.error("profile takes exactly one --impl")
        if len(opts.shapes) != 1:
            p.error("profile takes exactly one shape")
        if len(opts.dists) != 1:
            p.error("profile takes at most one --dist")
        opts.shape_token = opts.shapes_arg
    if opts.rounds is None:
        opts.rounds = 15 if opts.mode != "profile" else (3 if opts.profiler == "nsys" else 1)
    if opts.mode == "profile" and opts.profiler == "ncu" and opts.launches is None:
        opts.launches = 1
    for name in ("rounds", "warmup"):
        if getattr(opts, name) < 1:
            p.error(f"--{name} must be >= 1")
    if opts.launches is not None and opts.launches < 1:
        p.error("--launches must be >= 1")
    if opts.replica is None and os.environ.get("JOB_COMPLETION_INDEX", "").isdigit():
        opts.replica = int(os.environ["JOB_COMPLETION_INDEX"])
    elif opts.replica is None and ids.ENV_REPLICA in os.environ:
        # ACCELBENCH_REPLICA (section 14) is read here directly, not
        # through ids.env_run_identity, so a caller that sets only the
        # accelbench variable (a non-Kubernetes launcher, or a test) is
        # not silently given replica: null. Plain ``.isdigit()`` (never
        # true for a leading "-") plus an explicit error on anything
        # else, so "-1" and a non-numeric value both get a clean
        # argument error instead of silently falling through to 0.
        raw = os.environ[ids.ENV_REPLICA]
        if not raw.isdigit():
            p.error(f"{ids.ENV_REPLICA}={raw!r} is not a non-negative integer")
        opts.replica = int(raw)
    if opts.replica is None:
        # A non-null default: most invocations are a single replica, and
        # record_id/derived_record_id both embed replica positionally, so
        # null would otherwise appear inside them as the literal text
        # "None".
        opts.replica = 0
    elif opts.replica < 0:
        # A clean argument error here, not an uncaught InvalidRecord
        # later from a directly-supplied negative --replica.
        p.error(f"--replica must be >= 0, got {opts.replica}")
    # RFC #169 section 14, "Which run_id a benchmark uses". kernel-bench
    # itself runs one process per invocation and has no distributed
    # rendezvous of its own, but a caller can still start several
    # kernel-bench processes under one torchrun/torch.distributed
    # launcher; multi_rank is true whenever that launcher's own WORLD_SIZE
    # says there is more than one rank, so a multi-rank invocation with no
    # shared run_id is caught here instead of silently giving every rank
    # its own run_id.
    world_size = os.environ.get("WORLD_SIZE", "")
    multi_rank = world_size.isdigit() and int(world_size) > 1
    try:
        # The second element (an inherited workload run_id this run's own
        # id was generated to replace) is also what resolve_origin finds on
        # its own lowest-priority path below; opts.run_id is all this call
        # needs to keep.
        opts.run_id, _ = ids.resolve_run_id(opts.run_id, multi_rank=multi_rank)
    except ids.RunIdentityError as e:
        p.error(str(e))
    # The source of a bad attempt (--attempt, the ACCELBENCH_ATTEMPT
    # environment variable, or neither -- the generated default, which is
    # always valid) is named in the error, not only the value itself, so
    # "ACCELBENCH_ATTEMPT=a/b is not a valid accelbench id" says which
    # input to fix.
    attempt_source = ("--attempt" if opts.attempt
                      else ids.ENV_ATTEMPT if os.environ.get(ids.ENV_ATTEMPT) else None)
    opts.attempt = opts.attempt or os.environ.get(ids.ENV_ATTEMPT) or ids.default_attempt()
    try:
        ids.validate_run_id(opts.attempt)
    except ids.RunIdentityError as e:
        p.error(f"{attempt_source}={e}" if attempt_source else str(e))
    opts.interleave_group_id = ids.new_interleave_group_id()
    case_count = len(opts.shapes) * len(opts.dists)
    try:
        # --origin and ACCELBENCH_ORIGIN_RUN_ID raise for a multi-case
        # run instead of being silently ignored with a warning; only an
        # inherited workload run_id still warns.
        opts.origin_run_id, origin_warning = ids.resolve_origin(cli_origin=opts.origin, case_count=case_count)
    except ids.RunIdentityError as e:
        p.error(str(e))
    if origin_warning:
        print(f"kernel-bench: {origin_warning}", file=sys.stderr)
    opts.record_mode = opts.record_mode or opts.mode
    opts.profile_info = None
    # Defined only on the tune and bench subparsers respectively; always
    # present on opts so runner.py can read both unconditionally.
    opts.tuned_store_save = getattr(opts, "save_tuned_configs", None)
    opts.tuned_store_use = getattr(opts, "use_tuned_configs", None)
    opts.allow_triton_disk_cache = getattr(opts, "allow_triton_disk_cache", False)
    if opts.mode == "profile" and opts.out is None:
        opts.out = os.path.join(opts.out_dir, opts.run_id + ".jsonl")


def _list(op, backend_name="cuda"):
    # A bad suite file (the package's own, or one named by
    # KERNEL_BENCH_EXTRA_SUITES) must give the same clean argument-error
    # exit status every other kernel-bench failure this check can see
    # gives, not a raw traceback: shapes.table_names/.tables both reach
    # suites._load_all(), which raises SuiteError naming the file.
    try:
        for name in shapes.OPS:
            if op and name != op:
                continue
            print(f"{name} shapes:")
            for table in shapes.table_names(name):
                for row in shapes.tables(name)[table]:
                    extra = ""
                    if name == "attention" and row.phase:
                        extra = f" {row.phase} {'causal' if row.causal else 'non-causal'}"
                    dims = " ".join(f"{k}={v}" for k, v in row.dims().items())
                    print(f"  {table:6s} {row.id:6s} {dims}{extra}")
    except suites.SuiteError as e:
        print(f"kernel-bench: {e}", file=sys.stderr)
        return 2
    from . import backend as backend_mod

    try:
        back = backend_mod.get_backend(backend_name)
    except backend_mod.BackendNotFound as e:
        print(f"kernel-bench: {e}", file=sys.stderr)
        return 2
    try:
        cc = back.capability(0)
        status = lambda i: i.available(cc) or "available"  # noqa: E731
    except Exception as e:  # noqa: BLE001
        print(f"(no GPU or this backend's dependency is not here, availability not checked: {e!r})"[:200])
        status = lambda i: "-"  # noqa: E731
    print(f"implementations ({back.name}):")
    for name in shapes.OPS:
        if op and name != op:
            continue
        for i in back.implementations_for(name):
            print(f"  {i.op:9s} {i.name:28s} {'tunable ' if i.tunable else ''}{i.summary}; {status(i)}")
    return 0



# Exit statuses of bench and tune (README "Exit status").
EXIT_OK, EXIT_ERROR, EXIT_NOTHING_RAN = 0, 1, 3


def exit_status(records):
    """1 when a record failed (an error or a failed accuracy check); else 3
    when nothing was measured because every implementation was skipped (or
    none was selected); else 0. A skipped implementation alone is not a
    failure, but a run that measured nothing is not a success either."""
    from . import record

    if any(record.has_error(r) for r in records):
        return EXIT_ERROR
    if not records or all(record.is_skipped(r) for r in records):
        return EXIT_NOTHING_RAN
    return EXIT_OK


def _compare_exit_status(result):
    """1 when ``compare``'s result (``summarize``, ``compare_a`` or
    ``compare_b2`` -- they share this shape) has any record with an
    error or a failed accuracy check; else 0. The same rule
    ``exit_status`` above applies for bench and tune."""
    if result["errors"] or result["accuracy_failures"]:
        return EXIT_ERROR
    return EXIT_OK


def main(argv=None):
    p = parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    opts = p.parse_args(argv)
    if opts.mode == "list":
        return _list(opts.op, opts.backend)
    if opts.mode == "migrate":
        from . import migrate

        # One note per input line that was not migrated (already in the
        # new format, not a kernel-bench record at all, or unreadable --
        # see record.parse_legacy_lines), never a silent drop. Printed
        # right away, before any of the steps below that can abort the
        # whole batch, so a dropped-line note is never hidden by a later
        # error -- it is useful on every outcome, not only success.
        drop_notes, sources = [], []
        old_records = []
        for path in opts.files:
            old_records.extend(record.read_legacy_jsonl(path, drop_notes, sources))
        for note in drop_notes:
            print(f"kernel-bench: {note}", file=sys.stderr)
        try:
            new_records = migrate.migrate_records(old_records, attempt=opts.attempt, sources=sources)
        except migrate.MigrationError as e:
            p.error(str(e))
        try:
            # Every record is dumped (and so schema-validated) fully in
            # memory before --out is touched at all, so a record that fails
            # validation mid-batch never leaves a partial or zero-byte
            # --out file behind.
            lines = migrate.render_lines(new_records)
        except record.InvalidRecord as e:
            p.error(str(e))
        if not new_records:
            # Nothing to write -- --out is never created at all, not even
            # empty, so retrying with the same --out after fixing the
            # input does not first require deleting a zero-byte file.
            print(f"kernel-bench: no kernel-bench/v1 records found in {', '.join(opts.files)}; nothing "
                 "migrated", file=sys.stderr)
            return EXIT_NOTHING_RAN
        try:
            # Exclusive create, never append -- appending would let a
            # second migrate run against the same --out add a *second*
            # set of records with new, unrelated interleave group ids, so
            # compare would count one GPU as two units. Pick a new --out,
            # or migrate every input file in one run instead of running
            # migrate more than once against it. write_atomically writes
            # under a temporary name and links it into place only once
            # every line above is already known-good.
            migrate.write_atomically(opts.out, lines)
        except FileExistsError:
            p.error(f"{opts.out} already exists; migrate never appends to an existing file (it would "
                    "create a second, unrelated set of interleave group ids) -- pick a new --out, or "
                    "pass every input file to one migrate run")
        print(f"kernel-bench: migrated {len(new_records)} record(s) to {opts.out}", file=sys.stderr)
        return EXIT_OK
    if opts.mode == "compare":
        from . import compare

        # --include-profile only applies to ratios; per-group and
        # absolute say so rather than silently ignoring it.
        if opts.comparison != "ratios" and opts.include_profile:
            p.error("--include-profile only applies to --comparison ratios; --comparison "
                    f"{opts.comparison} always leaves profile records out")
        records, unreadable, schema_warnings, legacy = [], [], [], []
        for path in opts.files:
            records.extend(record.read_jsonl(path, unreadable, schema_warnings, legacy))
        # A file of only kernel-bench/v1 (#168) lines names the count and
        # the fix, and a comparison with nothing to compare is refused
        # outright, rather than printing an empty table silently.
        legacy_total = sum(n for _, n in legacy)
        legacy_note = ([f"{legacy_total} kernel-bench/v1 (#168) record(s) in {len(legacy)} file(s) were "
                        "not read (this schema is accelbench/v1alpha1 only): run 'kernel-bench migrate "
                        "FILE --out NEW.jsonl' first, then compare NEW.jsonl"] if legacy_total else [])
        if not records:
            reason = " (every record line found was kernel-bench/v1; migrate it first)" if legacy_total \
                else " (no accelbench/v1alpha1 record line was found)"
            p.error(f"no record to compare in {', '.join(opts.files)}{reason}")
        # (A) and (B2), reachable through this CLI as well as the Python
        # API, return the same four extra keys ``summarize`` does
        # (``errors``, ``skipped``, ``accuracy_failures``,
        # ``excluded_profile``), so one dispatch table reports and exits
        # the same way for all three instead of each looking only at
        # ``rows``.
        comparison_fn = {"ratios": compare.summarize, "per-group": compare.compare_a,
                        "absolute": compare.compare_b2}[opts.comparison]
        fn_kwargs = {"include_profile": opts.include_profile} if opts.comparison == "ratios" else {}
        try:
            result = comparison_fn(records, opts.baseline, **fn_kwargs)
        except ValueError as e:
            p.error(str(e))
        result["warnings"] = legacy_note + unreadable + schema_warnings + result["warnings"]
        report_fn = {"ratios": compare.format_report, "per-group": compare.format_report_a,
                    "absolute": compare.format_report_b2}[opts.comparison]
        if opts.json:
            for row in result["rows"]:
                print(json.dumps(row))
            # Standard output holds only the rows; the errors, accuracy
            # failures and warnings go to standard error.
            notes = compare.format_notes(result)
            if notes:
                print(notes.lstrip("\n"), file=sys.stderr)
        else:
            print(report_fn(result))
        return _compare_exit_status(result)
    opts.shapes_arg = opts.shapes
    _finish_case_opts(p, opts)

    from .runner import Writer

    writer = Writer(opts.out, stdout=not opts.no_stdout)
    if opts.mode == "profile":
        status = opts.backend_obj.profile_run(opts, writer)
        return status if status in (EXIT_OK, EXIT_NOTHING_RAN) else EXIT_ERROR
    from . import runner

    runner.run(opts, writer, backend=opts.backend_obj)
    return exit_status(writer.records)
