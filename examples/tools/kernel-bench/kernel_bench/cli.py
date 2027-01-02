"""Command line: ``python -m kernel_bench MODE ...``.

Modes:
  bench    time implementations of one op, interleaved on one GPU
  tune     run each implementation's own autotuner and record its choice
  profile  one (implementation, shape) under Nsight Systems or Nsight Compute
  compare  compare the records of one or more runs (--comparison ratios/per-group/absolute)
  list     shape tables and implementations
  migrate  convert kernel-bench/v1 (#168) records to accelbench/v1alpha1
  export   scrub internal information from records/derived files before publishing (RFC #169 section 9)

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
    p.add_argument("--kv-layout", choices=("vllm",), default="vllm",
                   help="paged_attention: the paged KV-cache's own memory layout (Issue #184); "
                        "vllm (default, the only one implemented today): [num_blocks, block_size, "
                        "2, kv_heads, D], K and V interleaved on one shared buffer, the layout "
                        "vLLM's own attention backends use")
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
                   help="print the rows as JSON lines, unscrubbed (errors and warnings go to standard "
                        "error); refused together with --format md/csv, which publish a scrubbed table "
                        "instead")
    c.add_argument("--format", choices=("text", "md", "csv"), default="text",
                   help="text (default, fixed-width columns), md (GitHub-flavoured markdown table) or csv "
                        "(RFC 4180); md and csv add a source_run_ids column naming the opaque run id(s) "
                        "behind every row (RFC #169 section 4); refused together with --json")
    c.add_argument("--deny-file", default=None, metavar="FILE",
                   help="one team/customer name per line, added to the known-sensitive-value check for "
                        "every record behind a --format md/csv table, the same as 'kernel-bench export "
                        "--public --deny-file'; ignored for --format text/--json, which are never scrubbed")
    c.add_argument("--show-secrets", action="store_true",
                   help="same as 'kernel-bench export --public --show-secrets': a PublicExportLeak "
                        "refusal from a --format md/csv table includes the actual matched text, not only "
                        "the field path and category")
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
    e = sub.add_parser("export", help="scrub internal information before publishing (RFC #169 section 9)")
    e.add_argument("files", nargs="+",
                   help="accelbench/v1alpha1 JSONL files (records) and/or accelbench/derived/v1alpha1 JSON "
                        "files (derived/ files); each file's own 'schema' decides which it is")
    e.add_argument("--public", action="store_true", required=True,
                   help="the only export this implements (RFC #169 section 9); required so a future, less "
                        "strict export mode is never reached just by omitting a flag")
    e.add_argument("--out", required=True,
                   help="scrubbed accelbench/v1alpha1 JSONL file to write the records to (created fresh; "
                        "refuses any existing file, even an empty one, rather than appending to it)")
    e.add_argument("--derived-out-dir", default=None, metavar="DIR",
                   help="directory to write each scrubbed derived/ file under, at its own rebuilt "
                        "derived/<replica>-<attempt>/<n>/<extractor>-<version>.json path; required when a "
                        "derived/ file is among the inputs")
    e.add_argument("--map-out", default=None, metavar="FILE",
                   help="private JSON file mapping every opaque substitute this export handed out back to "
                        "the real value it stands for (export.ExportState.mapping); never written unless "
                        "given explicitly, and never meant to be published -- it exists only so the "
                        "operator who ran this export can trace a substitute back later. A substitute from "
                        "one export never matches the same real value's substitute from a separate export "
                        "(a fresh, random nonce every time), so this file and the --out it maps are a pair: "
                        "neither is useful without the other")
    e.add_argument("--deny-file", default=None, metavar="FILE",
                   help="one team/customer name per line, added to the known-sensitive-value check for "
                        "every record in this batch, on top of what that check already collects from each "
                        "record's own 'drop'/'replace' fields -- for a name this schema has no field of "
                        "its own for (a customer's name mentioned nowhere a field declares, for example) "
                        "but the operator knows is internal regardless. Matched case-insensitively, with "
                        "only a letter or digit counted as a word boundary")
    e.add_argument("--show-secrets", action="store_true",
                   help="when a PublicExportLeak refusal is raised, include the actual matched text in the "
                        "error message, not only the field path and category -- off by default, since a "
                        "refusal is for deciding whether to fix an export, not a second place for the value "
                        "it complains about to get written into a terminal or a log")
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
                    elif name == "paged_attention":
                        extra = f" {'causal' if row.causal else 'non-causal'}"
                        if row.sliding_window is not None:
                            extra += f" window={row.sliding_window}"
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
    if opts.mode == "export":
        from . import export as export_mod

        if os.path.exists(opts.out):
            # Two separate "export --out existing.jsonl" invocations each
            # start a fresh ExportState, so two different real runs could
            # each become, for example, run_id-0 and collide under the
            # very same opaque substitute; refuse rather than risk that,
            # instead of trying to make substitutes consistent across two
            # separate calls. An existing but still-empty file is refused
            # too, never specially allowed: a concurrent export's own
            # freshly-created file is also empty until its first flush,
            # so "empty" is never evidence this path is safe to reuse,
            # only evidence that whatever created it has not written
            # anything yet.
            p.error(f"--out {opts.out!r} already exists; write one export to one new file")
        map_out_fd = None
        if opts.map_out:
            # --map-out must never resolve to the same file as --out, or
            # to anything inside --derived-out-dir: the public export and
            # its own private mapping sharing one path or directory tree
            # would let whichever write happens last silently clobber the
            # other, with nothing here to catch it.
            map_out_resolved = os.path.realpath(opts.map_out)
            if map_out_resolved == os.path.realpath(opts.out):
                p.error(f"--map-out {opts.map_out!r} resolves to the same file as --out {opts.out!r}; "
                        "the public export and its own private mapping must never be the same file")
            if opts.derived_out_dir:
                derived_dir_resolved = os.path.realpath(opts.derived_out_dir)
                if map_out_resolved == derived_dir_resolved \
                        or map_out_resolved.startswith(derived_dir_resolved + os.sep):
                    p.error(f"--map-out {opts.map_out!r} resolves to a path inside --derived-out-dir "
                            f"{opts.derived_out_dir!r}; the public derived/ files and the private mapping "
                            "must never share a directory tree")
            if os.path.exists(opts.map_out):
                # A fast, non-reserving check only: failing early here, on
                # an obviously-bad path, saves reading and exporting a
                # whole batch for nothing. It is not this field's only
                # guard -- the exclusive reservation below, made right
                # before --out is opened, is the one that actually closes
                # the race this message describes (another export's own
                # just-reserved mapping file is also empty until that
                # export finishes and writes it, so deleting and
                # recreating it here would let this process silently
                # steal that reservation out from under the export that
                # is still holding it open, and then write its own
                # mapping to the now-unlinked file while reporting
                # success -- losing that other export's mapping with no
                # error from either side).
                p.error(f"--map-out {opts.map_out!r} already exists; write one export's mapping to one "
                        "new file")
            # The reservation itself (the exclusive os.open that actually
            # creates this file) happens much later in this function, only
            # once every input has been read, validated and serialized to
            # its final JSON text -- never here, while the batch has not
            # even been opened yet. Reserving this early left a window
            # (closed below) in which an unrelated failure reading or
            # validating the batch -- a bad input path, invalid JSON, a
            # missing --derived-out-dir, an unreadable --deny-file -- had
            # already created this file and had no cleanup step of its
            # own to remove it again, so retrying the same command after
            # fixing that unrelated problem then found an orphaned, still-
            # empty --map-out in the way.

        def _release_reserved_map_out():
            # Called on every failure path between the reservation (made
            # much later in this function, just before --out is opened)
            # and the one successful write at the very end of this
            # command: this process's own reserved, still-empty
            # --map-out file must never be left behind just because
            # something else about this export failed later -- an empty
            # file at this path looks exactly like another concurrent
            # export's own fresh reservation, which is the one thing the
            # exists-and-refuse check above exists to tell apart from "no
            # one is using this path". Safe to call more than once, or
            # when nothing was ever reserved (map_out_fd is None) or
            # already released by an earlier cleanup on this same path.
            if map_out_fd is None:
                return
            try:
                os.close(map_out_fd)
            except OSError:
                pass
            try:
                os.remove(opts.map_out)
            except OSError:
                pass

        state = export_mod.ExportState()
        records_in, derived_in = [], []
        for path in opts.files:
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
            except OSError as e:
                p.error(f"{path}: could not be read: {e}")
            except UnicodeDecodeError as e:
                p.error(f"{path}: is not valid UTF-8 text: {e}")
            try:
                obj = json.loads(text)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                # A record's own identifying field is "record" (its value
                # record.SCHEMA_ID); a derived/ envelope's is "schema" (its
                # value export_mod.DERIVED_SCHEMA_ID) -- two different key
                # names on purpose ("record" matches RFC #169 section 4's
                # field table and #168's own legacy key), so both are
                # checked by their own field, never by assuming the two
                # envelopes share one key name.
                if obj.get("schema") == export_mod.DERIVED_SCHEMA_ID:
                    derived_in.append(obj)
                elif obj.get("record") == record.SCHEMA_ID:
                    records_in.append(obj)
                else:
                    # Named outright, rather than falling through to
                    # per-line parsing and silently finding nothing. The
                    # field's own value is an arbitrary, unvalidated
                    # string from the input file at this point -- shown
                    # only with --show-secrets, the same as every other
                    # identity-revealing message this mode can print.
                    if opts.show_secrets:
                        p.error(f"{path}: this file is neither a {record.SCHEMA_ID!r} record (field "
                                f"\"record\" {obj.get('record')!r}) nor a {export_mod.DERIVED_SCHEMA_ID!r} "
                                f"derived file (field \"schema\" {obj.get('schema')!r})")
                    else:
                        p.error(f"{path}: this file is neither a {record.SCHEMA_ID!r} record nor a "
                                f"{export_mod.DERIVED_SCHEMA_ID!r} derived file (pass --show-secrets to "
                                "see its \"record\"/\"schema\" field)")
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    line_obj = json.loads(line)
                except ValueError:
                    p.error(f"{path}:{lineno}: not valid JSON")
                if isinstance(line_obj, dict) and line_obj.get("record") == record.SCHEMA_ID:
                    records_in.append(line_obj)
                elif isinstance(line_obj, dict) and line_obj.get("schema") == export_mod.DERIVED_SCHEMA_ID:
                    derived_in.append(line_obj)
                else:
                    if opts.show_secrets:
                        rec_field = line_obj.get("record") if isinstance(line_obj, dict) else None
                        schema_field = line_obj.get("schema") if isinstance(line_obj, dict) else None
                        p.error(f"{path}:{lineno}: this line is neither a {record.SCHEMA_ID!r} record "
                                f"(field \"record\" {rec_field!r}) nor a {export_mod.DERIVED_SCHEMA_ID!r} "
                                f"derived file (field \"schema\" {schema_field!r})")
                    else:
                        p.error(f"{path}:{lineno}: this line is neither a {record.SCHEMA_ID!r} record "
                                f"nor a {export_mod.DERIVED_SCHEMA_ID!r} derived file (pass "
                                "--show-secrets to see its \"record\"/\"schema\" field)")
        if derived_in and not opts.derived_out_dir:
            p.error("--derived-out-dir is required when a derived/ file is among the inputs")
        if derived_in and os.path.exists(opts.derived_out_dir) and not os.path.isdir(opts.derived_out_dir):
            # A --derived-out-dir that exists as a regular file (or any
            # other non-directory) is not caught by the directory-
            # emptiness check below: os.path.isdir is simply False for
            # it, so that check never fires at all. Refused here instead,
            # before anything is written.
            p.error(f"--derived-out-dir {opts.derived_out_dir!r} already exists and is not a directory")
        if derived_in and os.path.isdir(opts.derived_out_dir) and os.listdir(opts.derived_out_dir):
            # The same "--out must not already hold content" reasoning
            # above, for --derived-out-dir -- a second export into a
            # directory a previous one already populated could land a
            # derived file at a path the exclusive-create below would
            # not catch (this run's own records_in is unrelated to what
            # wrote the existing files), so the directory starts empty
            # instead.
            p.error(f"--derived-out-dir {opts.derived_out_dir!r} already exists and is not empty; write "
                    "one export to one new directory")
        deny_known = set()
        if opts.deny_file:
            try:
                with open(opts.deny_file, encoding="utf-8") as f:
                    deny_known |= {line.strip() for line in f if line.strip()}
            except OSError as e:
                p.error(f"--deny-file {opts.deny_file!r} could not be read: {e}")
            except UnicodeDecodeError as e:
                p.error(f"--deny-file {opts.deny_file!r} is not valid UTF-8 text: {e}")
        batch_known = set()
        try:
            # Every input is validated against its own schema before
            # anything about it is collected or exported: collect_
            # sensitive_values' own recursion assumes record.check/
            # _check_derived already accepted the shape it is walking,
            # so a malformed input (a list where this schema declares a
            # string, for example) reaching the collector first -- or
            # reaching it outside this try at all -- could raise an
            # uncaught exception instead of the same clean, caught
            # refusal every other invalid input gets below.
            for r in records_in:
                record.check(r, opts.show_secrets)
            for d in derived_in:
                export_mod._check_derived(d, opts.show_secrets)  # noqa: SLF001
            # Collected from every input of this batch before any of
            # them is scrubbed, so a value that leaks only from a
            # *different* record than the one being checked is still
            # caught, the same as one that record's own "drop"/
            # "replace" fields hold. Kept strictly apart from
            # deny_known above: batch_known is auto-collected
            # (export_mod.collect_sensitive_values already subtracts
            # this schema's own vocabulary and the public op/phase
            # taxonomy from it, and export_record/export_derived
            # subtract it further still -- a field's own allow-list
            # exemption applies to this half), while deny_known is an
            # operator's own named list, checked on every field
            # regardless of that field's own allow-list, and never
            # subtracted at all. Merging the two into one set here, as
            # a single "known" bucket, would let an ordinary batch-
            # collected schema word (for example the literal key
            # "config", collected because it is wholesale "replace"
            # inside another record's own free-form candidates[]
            # entry) wrongly abort a *different* record's own,
            # perfectly legitimate same-named field.
            for r in records_in:
                batch_known |= export_mod.collect_sensitive_values(r, record.SCHEMA)
            for d in derived_in:
                batch_known |= export_mod.collect_sensitive_values(d, export_mod.DERIVED_SCHEMA)
            exported_records = [export_mod.export_record(r, state, batch_known, deny_known, opts.show_secrets)
                                for r in records_in]
            exported_derived = [export_mod.export_derived(d, state, batch_known, deny_known, opts.show_secrets)
                                for d in derived_in]
        except (export_mod.UnknownSchemaVersion, export_mod.PublicExportLeak, export_mod.InvalidDerivedFile,
                record.InvalidRecord, ValueError) as e:
            # --map-out is not reserved until well after this point (see
            # below, just before --out is opened), so there is nothing of
            # its own to release here yet.
            p.error(str(e))
        # Every derived file's own output path is computed and checked
        # for an in-batch collision (two derived inputs of *this*
        # invocation resolving to the same path) before --out is touched
        # at all -- the directory-emptiness check above already rules
        # out a collision with an *earlier* invocation's files, but not
        # with each other, and a partial export (--out written, then
        # aborted partway through the derived files) is worse than
        # refusing up front.
        derived_out_paths = [os.path.join(opts.derived_out_dir, export_mod.derived_output_path(rec))
                              for rec in exported_derived]
        seen_paths = {}
        for out_path in derived_out_paths:
            if out_path in seen_paths:
                # --map-out is not reserved until just before --out is
                # opened, well after this point, so there is nothing of
                # this process's own to release here yet.
                p.error(f"two derived inputs both resolve to {out_path!r} after export; "
                        "each record_id/extractor/extractor_version combination needs its own output path")
            seen_paths[out_path] = True
        # Every record, derived file and (if requested) the mapping is
        # serialized to its final JSON text here, before any output file
        # is opened at all -- a non-finite float (NaN/Infinity) slipping
        # through some other field's own validator is exactly what
        # json.dumps(allow_nan=False) itself refuses, and refusing it
        # here, up front, means that refusal can never happen midway
        # through a write loop with some earlier records already
        # flushed to --out and a derived file or two already on disk.
        # The message below names no record content -- json.dumps' own
        # ValueError text for this case is always the same fixed
        # sentence regardless of which value triggered it.
        try:
            serialized_records = [json.dumps(rec, allow_nan=False, separators=(", ", ": "))
                                   for rec in exported_records]
            serialized_derived = [json.dumps(rec, allow_nan=False, separators=(", ", ": "))
                                   for rec in exported_derived]
            serialized_mapping = json.dumps(state.mapping(), allow_nan=False, separators=(", ", ": "),
                                             indent=2) if opts.map_out else None
        except ValueError as e:
            # Same as the collision check just above: --map-out's own
            # reservation does not happen until just before --out is
            # opened, below, so nothing of this process's own is
            # reserved yet at this point in the function.
            p.error(f"this batch cannot be serialized: {e}")
        # --out is opened exclusively (O_CREAT | O_EXCL), not a plain
        # "a" (append) open: the same race-safety guarantee --map-out's
        # own reservation above already has. "a" never refuses an
        # existing file, so a second, concurrent "export --out
        # existing.jsonl" could still have both invocations append
        # their own, differently-numbered records into one file,
        # mixing two unrelated ExportStates' opaque substitutes the way
        # the early, non-atomic existence check above cannot by itself
        # prevent (that check and this open are two separate syscalls,
        # with a window between them).
        # --map-out's own reservation is made here, right before --out is
        # opened, only now that every input has been read, validated,
        # exported and serialized to its final JSON text -- never any
        # earlier (see the early, non-reserving existence check near the
        # top of this function, and its own comment on why reserving
        # before that point would leave a window with no cleanup of its
        # own). Exclusive create (O_CREAT | O_EXCL), mode 0600 -- the
        # same race-safety guarantee --out's own open just below has, and
        # the private mapping's own file is never group/world-readable
        # even for the brief window before its content is written.
        if opts.map_out:
            try:
                map_out_fd = os.open(opts.map_out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                # Another process (or this same path reserved and raced
                # against between the early, non-reserving existence
                # check above and this exclusive create) got there
                # first; nothing of this process's own to release, since
                # its own open never succeeded.
                p.error(f"--map-out {opts.map_out!r} already exists; write one export's mapping to one "
                        "new file")
            except OSError as e:
                # A typo'd directory, a missing parent, a permissions
                # problem -- any failure other than the file already
                # existing. Named here, with the underlying OSError's own
                # text, rather than left to propagate as an uncaught
                # traceback.
                p.error(f"--map-out {opts.map_out!r} could not be created: {e}")
        # Any FileExistsError here refuses outright, with no fallback
        # that reopens and re-checks the existing file's size: a file a
        # concurrent export has just created is also empty until its
        # first flush, so "the existing file happens to be empty right
        # now" is never evidence this process is the only writer --
        # retrying the open on that basis would let both processes write
        # from offset 0 and corrupt or interleave the output. There is
        # exactly one writer of exactly one new file, or a clean refusal;
        # nothing in between.
        try:
            out_fd = os.open(opts.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            # Whether the collision is with an unrelated pre-existing
            # --out or with --map-out's own file just reserved above
            # (letter-case folding on a case-insensitive filesystem, the
            # macOS/Windows default, can make this exclusive create find
            # that same reservation already there under the other
            # case-spelling), this process's own reservation is released
            # either way -- a failed export never leaves --map-out's own
            # private file behind.
            _release_reserved_map_out()
            p.error(f"--out {opts.out!r} already exists; write one export to one new file")
        except OSError as e:
            # Same reasoning as --map-out's own OSError handler above: a
            # typo'd directory or similar, named with its own text rather
            # than left as an uncaught traceback, and --map-out's own
            # reservation released either way.
            _release_reserved_map_out()
            p.error(f"--out {opts.out!r} could not be created: {e}")
        # os.path.realpath's own string comparison, above, cannot see a
        # collision that is only a matter of letter case on a
        # case-insensitive filesystem (the macOS/Windows default): two
        # differently-cased paths can still resolve to the exact same
        # inode, which the realpath-based check never notices because it
        # never asks the filesystem itself. os.path.samefile does ask the
        # filesystem (by device/inode, immune to case-folding), but it
        # needs both paths to already exist -- true here for the first
        # time, now that --out itself is created/opened, so it is
        # checked once more right before the write that would otherwise
        # silently land in --map-out's own reserved file.
        # The whole write phase below -- --out's own content, every
        # derived file, and finally the mapping -- is one outer try: any
        # OSError that is not already one of the more specific cases
        # caught inline (a full disk, a permissions change racing this
        # process, a derived file's own parent directory disappearing
        # out from under os.makedirs) releases --map-out's own
        # reservation and reports a clean error, the same as every
        # earlier failure path in this function, rather than an
        # uncaught traceback. FileExistsError (a subclass of OSError) is
        # still caught first, and more specifically, at the one point
        # below that treats it as its own distinct outcome. Any other
        # exception -- an operator's own Ctrl-C (KeyboardInterrupt, a
        # BaseException, not an Exception/OSError) mid-write, or a bug
        # this function did not anticipate -- is not a clean, nameable
        # CLI error the way an OSError is: it still removes every piece
        # of partial output the same way, below, but is re-raised as
        # itself afterward rather than turned into a p.error(...) exit,
        # since swallowing an interrupt or an unexpected exception into
        # "exit 2" would hide what actually happened and would still
        # look like an ordinary argument error to a caller's own exit-
        # code check.
        written_derived_paths = []
        created_derived_dirs = []

        def _cleanup_failed_write():
            # Called from every failure point in the write phase below (a
            # same-file collision between --out and --map-out, a derived
            # file losing a race to its own exclusive create, or any
            # other OSError such as a full disk partway through): removes
            # every piece of output this call has itself already
            # written -- --out, whatever of it was flushed, every derived
            # file this loop had already created (recorded the moment its
            # own exclusive create succeeds, whether or not the write that
            # follows it also does), and every directory this loop itself
            # created to hold one -- not only --map-out's own reservation.
            # Without this, a failed export could leave a complete-looking
            # --out with no matching mapping, a derived file a corrected
            # retry of the same command would then refuse to overwrite as
            # "already wrote", or a directory it would refuse to write
            # into as "already exists and is not empty".
            _release_reserved_map_out()
            for written_path in written_derived_paths:
                try:
                    os.remove(written_path)
                except OSError:
                    pass
            # Deepest first: a directory this loop also created is only
            # empty, and so only removable, once every file and every
            # child directory inside it is already gone.
            for created_dir in sorted(created_derived_dirs, key=lambda d: d.count(os.sep), reverse=True):
                try:
                    os.rmdir(created_dir)
                except OSError:
                    pass
            try:
                os.remove(opts.out)
            except OSError:
                pass

        try:
            with os.fdopen(out_fd, "a", encoding="utf-8") as f:
                if opts.map_out and os.path.exists(opts.map_out) and os.path.samefile(opts.out, opts.map_out):
                    f.close()
                    _cleanup_failed_write()
                    p.error(f"--out {opts.out!r} and --map-out {opts.map_out!r} resolve to the same file on "
                            "this filesystem (likely a case-only difference on a case-insensitive "
                            "filesystem); the public export and its own private mapping must never be the "
                            "same file")
                for line in serialized_records:
                    f.write(line + "\n")
            for out_path, line in zip(derived_out_paths, serialized_derived):
                out_dir = os.path.dirname(out_path)
                # Every ancestor directory os.makedirs is about to create,
                # not only out_dir itself, walked and recorded before the
                # call so that only a directory this call actually created
                # (never one that already existed) is ever removed on
                # cleanup below.
                probe = out_dir
                while probe and not os.path.isdir(probe):
                    created_derived_dirs.append(probe)
                    probe = os.path.dirname(probe)
                os.makedirs(out_dir, exist_ok=True)
                try:
                    # Exclusive create, not "w": still the race-safety
                    # backstop for a collision the pre-checks above cannot
                    # see (a concurrent process, or a symlink) -- the
                    # in-batch and directory-emptiness checks above are what
                    # catch the ordinary case before any file is written.
                    with open(out_path, "x", encoding="utf-8") as f:
                        # Recorded the instant the exclusive create itself
                        # succeeds, before the write below -- never when a
                        # FileExistsError from open() above means this path
                        # belongs to another process, and never deferred
                        # until after f.write, which could itself still
                        # fail and leave a truncated file on disk with no
                        # cleanup entry for it.
                        written_derived_paths.append(out_path)
                        f.write(line)
                except FileExistsError:
                    _cleanup_failed_write()
                    p.error(f"{out_path} already exists; refusing to overwrite a derived file this export "
                            "already wrote")
            if opts.map_out:
                # Its content is written last, after --out and every derived
                # file are already safely on disk -- if something above had
                # failed partway, there would be no mapping whose own
                # substitutes do not fully match what actually got published
                # -- but the file itself (and its 0600 mode) was already
                # reserved, exclusively, before any of that public content
                # was written, closing the window a bare "did it exist
                # already" check followed by a later plain "w" open would
                # leave.
                # serialized_mapping, not a fresh json.dump(state.mapping(), ...)
                # here: state.mapping() was already serialized, and checked for
                # a non-finite value, in the one up-front serialization step
                # above, before --out or any derived file was even opened --
                # calling json.dump a second time here would re-derive the same
                # text from the same state (harmless today, since nothing
                # mutates state.mapping() in between), but it would also quietly
                # stop being the thing that step's own non-finite check actually
                # covers the moment the two ever diverged.
                with os.fdopen(map_out_fd, "w", encoding="utf-8") as f:
                    f.write(serialized_mapping)
        except OSError as e:
            _cleanup_failed_write()
            p.error(f"writing the export failed: {e}")
        except BaseException:
            # KeyboardInterrupt and every other non-OSError exception:
            # cleaned up the same as an OSError, then re-raised as
            # itself -- never converted to a p.error(...) exit, which
            # would misreport an interrupt or an unanticipated bug as an
            # ordinary argument error.
            _cleanup_failed_write()
            raise
        print(f"kernel-bench: exported {len(exported_records)} record(s) to {opts.out}"
              + (f" and {len(exported_derived)} derived file(s) to {opts.derived_out_dir}" if derived_in else "")
              + (f" (mapping: {opts.map_out})" if opts.map_out else ""),
              file=sys.stderr)
        return EXIT_OK
    if opts.mode == "compare":
        from . import compare

        # --include-profile only applies to ratios; per-group and
        # absolute say so rather than silently ignoring it.
        if opts.comparison != "ratios" and opts.include_profile:
            p.error("--include-profile only applies to --comparison ratios; --comparison "
                    f"{opts.comparison} always leaves profile records out")
        if opts.json and opts.format != "text":
            # --json's own rows are never run through export.export_record
            # at all (they are not meant for publishing); silently letting
            # --json win over a --format md/csv the caller also asked for
            # would print those same unscrubbed rows under a flag whose
            # whole point is the opposite guarantee, with nothing to say
            # so -- refused outright instead.
            p.error(f"--json and --format {opts.format} are both given; --json's own rows are never "
                    "scrubbed for publishing, so combining it with a publishing format is refused rather "
                    "than silently picking one")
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
        if opts.format in ("md", "csv"):
            # Every record is validated before comparison_fn (summarize/
            # compare_a/compare_b2, below) ever touches it, not only
            # afterward when building the published table: that
            # function's own aggregation (accuracy_summary among others)
            # assumes the shape record.check already accepted -- for
            # example, that a free-form field the schema declares an
            # object actually is one -- and compare's own earlier read
            # (record.read_jsonl) never runs that check at all; only
            # export --public and this path do. Validating here, before
            # the comparison itself runs rather than only when the
            # md/csv branch below gets to building its table, means a
            # malformed record gets the same clean, caught refusal every
            # other invalid export input gets, never an uncaught
            # exception from inside an aggregation step that runs for
            # every format, including this one.
            from . import export as export_mod

            try:
                for r in records:
                    record.check(r, opts.show_secrets)
            except (export_mod.UnknownSchemaVersion, record.InvalidRecord, ValueError) as e:
                p.error(f"--format {opts.format} publishes a table, so every record behind it must itself "
                        f"pass 'kernel-bench export --public': {e}")
        # (A) and (B2), reachable through this CLI as well as the Python
        # API, return the same four extra keys ``summarize`` does
        # (``errors``, ``skipped``, ``accuracy_failures``,
        # ``excluded_profile``), so one dispatch table reports and exits
        # the same way for all three instead of each looking only at
        # ``rows``.
        comparison_fn = {"ratios": compare.summarize, "per-group": compare.compare_a,
                        "absolute": compare.compare_b2}[opts.comparison]
        fn_kwargs = {"include_profile": opts.include_profile} if opts.comparison == "ratios" else {}
        # A published (md/csv) table never builds its rows straight from
        # the raw records and redacts only a few hand-picked fields
        # (run_id, replica, layout, accuracy error, warnings) at render
        # time -- every other cell (input, impl, accelerator, toolchain,
        # shape, ...) would then carry whatever the raw record held, with
        # no rule of its own. The comparison itself (ratios, medians,
        # accuracy, ...) still runs on the real records
        # -- those numbers are not secret, and an aggregate like a pooled
        # median has no single record to run through export.export_record
        # in the first place -- but every one of ``table_fn``'s own
        # formatters (format_table/_a/_b2) now runs each row's own record
        # through export.export_record, with one ExportState shared across
        # the table, before reading the shape/accelerator/toolchain/input
        # cell off it (see compare.py's ``_export_sample``); the raw
        # record(s) behind a row are kept too (``_sample``/``_units``) so
        # a library caller of compare_a/compare_b2/summarize who never
        # goes through this CLI still gets the same guarantee -- for
        # (B1)/(B2), every record pooled into a row, not only the one a
        # cell happens to be read from. A record that export --public
        # would itself refuse (unknown schema major, a leak the safety
        # net below catches, or one that fails validation) is caught
        # where table_fn runs it, below.
        try:
            result = comparison_fn(records, opts.baseline, **fn_kwargs)
        except ValueError as e:
            # comparison_fn's own ValueError text can name a real
            # accelerator type or implementation (for example "no
            # default baseline for accelerator type acme-internal-npu");
            # --format md/csv publishes a table, so this message gets
            # the same reveal-gated treatment every other refusal in
            # this mode already has -- a fixed, field-free message
            # unless --show-secrets is given. --format text already
            # shows every other raw value, so it is unaffected.
            if opts.format in ("md", "csv") and not opts.show_secrets:
                p.error(f"{opts.comparison} comparison failed (pass --show-secrets to see why)")
            p.error(str(e))
        result["warnings"] = legacy_note + unreadable + schema_warnings + result["warnings"]
        report_fn = {"ratios": compare.format_report, "per-group": compare.format_report_a,
                    "absolute": compare.format_report_b2}[opts.comparison]
        table_fn = {"ratios": compare.format_table, "per-group": compare.format_table_a,
                    "absolute": compare.format_table_b2}[opts.comparison]
        if opts.json:
            # Every row carries "_sample"/"_units"/"_record"/
            # "_collided_ids" -- the real record(s) a published table's
            # own formatters read before scrubbing them, and bookkeeping
            # for those same formatters -- internal to compare.py, never
            # part of --json's own row shape; stripped the same way
            # regardless
            # of whether this row's own comparison even reduces a real
            # record to a cell at all (an aggregate row has none).
            for row in result["rows"]:
                print(json.dumps({k: v for k, v in row.items() if not k.startswith("_")}))
            # Standard output holds only the rows; the errors, accuracy
            # failures and warnings go to standard error.
            notes = compare.format_notes(result)
            if notes:
                print(notes.lstrip("\n"), file=sys.stderr)
        elif opts.format in ("md", "csv"):
            # md and csv are meant to be published (RFC #169 section 4,
            # finding F4); notes and warnings are not table data, so for
            # those two formats they go to standard error (same as
            # --json) instead of after the table on standard out, where a
            # publishing pipeline would otherwise capture them as if they
            # were part of the published artifact. export_mod is already
            # imported and bound above, in the opts.format in ("md",
            # "csv") branch this elif can only be reached after.
            deny_known = set()
            if opts.deny_file:
                try:
                    with open(opts.deny_file, encoding="utf-8") as f:
                        deny_known |= {line.strip() for line in f if line.strip()}
                except OSError as e:
                    p.error(f"--deny-file {opts.deny_file!r} could not be read: {e}")
                except UnicodeDecodeError as e:
                    p.error(f"--deny-file {opts.deny_file!r} is not valid UTF-8 text: {e}")
            try:
                # Every record already passed record.check above, before
                # comparison_fn ever ran -- collect_sensitive_values'
                # own recursion assumes the shape it is walking already
                # passed validation, so nothing here needs to re-run that
                # check; only the auto-collection and the leak scan
                # table_fn itself runs remain.
                # Same two-bucket split as the export subcommand above,
                # and for the same reason: batch_known is auto-collected
                # (and already has this schema's own vocabulary and the
                # public op/phase taxonomy subtracted out of it, by
                # collect_sensitive_values itself), subject to each
                # field's own allow-list exemption; deny_known is the
                # operator's own named list, checked on every field
                # regardless of that field's own allow-list, and never
                # subtracted. Merging the two buckets into one set lets
                # an ordinary batch-collected schema word from one
                # record wrongly abort a different record's own
                # same-named, perfectly legitimate field.
                batch_known = set()
                for r in records:
                    batch_known |= export_mod.collect_sensitive_values(r, record.SCHEMA)
                table_text = table_fn(result["rows"], opts.format, batch_known, deny_known, opts.show_secrets)
            except (export_mod.UnknownSchemaVersion, export_mod.PublicExportLeak, record.InvalidRecord,
                    ValueError) as e:
                p.error(f"--format {opts.format} publishes a table, so every record behind it must itself "
                        f"pass 'kernel-bench export --public': {e}")
            print(table_text)
            # format_notes prints raw, unscrubbed text (run_ids, replica
            # numbers, accuracy/error text) -- fine for --json (never
            # meant for publishing in the first place), but not for a
            # format whose whole point is "safe to publish": the
            # redacted counts-only form is used here instead, unless an
            # operator explicitly asked to see the raw text.
            notes = compare.format_notes(result) if opts.show_secrets else compare.format_notes_redacted(result)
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
