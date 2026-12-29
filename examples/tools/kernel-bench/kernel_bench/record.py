"""The result record: one JSON object per line (JSON Lines).

Every mode writes the same record, one per (implementation, case), where a
case is one shape with one dtype, layout and input distribution. Each line
starts with ``{"record": "kernel-bench/v1"`` so that records can be picked out
of a container log that also holds other output. The fields are accelerator
neutral: ``accelerator.type`` says which backend wrote the record, and the
backend-specific details sit under ``accelerator`` and ``toolchain``.

Every record names its run (``run_id``), its input distribution
(``input.distribution``) and its timing method (``timing.method``), also a
record with ``error`` set, so that no record can be read without them. A
record with ``error`` set has no timing result (``ms_median``, ``ms_p10``,
``ms_p90`` and ``tflops`` are null); a record without ``error`` has one.
``validate`` checks this and the field types; ``dumps`` refuses a record
that ``validate`` rejects. ``has_error`` is true for a record with ``error``
set and for one whose accuracy check failed (``accuracy.error``).
"""

import datetime
import json
import secrets

RECORD_ID = "kernel-bench/v1"
MODES = ("bench", "tune", "profile")
CONFIG_SOURCES = (
    "library",    # chosen inside a vendor library (cuBLAS, cuDNN); not visible
    "internal",   # chosen by the implementation's own dispatch code
    "heuristic",  # a shape-based rule of the implementation, no measurement
    "autotune",   # the implementation's autotuner measured candidates
    "cache",      # a config loaded from a tuned-config store (--use-tuned-configs), no measurement this run
)

# Field name -> allowed types. None means JSON null.
_NUM = (int, float)
FIELDS = {
    "record": (str,),
    "run_id": (str,),
    "mode": (str,),
    "replica": (int, type(None)),
    "time_utc": (str,),
    "accelerator": (dict,),
    "toolchain": (dict,),
    "impl": (str,),
    "impl_source": (dict, type(None)),
    "op": (str,),
    "shape": (dict,),
    "dtype": (str,),
    "layout": (dict,),
    "input": (dict,),
    "config": (dict,),
    "timing": (dict,),
    "ms_median": _NUM + (type(None),),
    "ms_p10": _NUM + (type(None),),
    "ms_p90": _NUM + (type(None),),
    "flops": (int, type(None)),
    "flops_convention": (str,),
    "tflops": _NUM + (type(None),),
    "accuracy": (dict, type(None)),
    "warmup": (dict, type(None)),
    "profile": (dict, type(None)),
    "error": (str, type(None)),
    "skipped": (str, type(None)),
}

ACCELERATOR_REQUIRED = ("type", "name", "driver")
TOOLCHAIN_REQUIRED = ("name", "python", "packages")
INPUT_REQUIRED = ("distribution", "params", "seed")
TIMING_REQUIRED = ("method", "rounds", "launches_per_round", "ms_rounds")
# The timing result: set in a record that was measured, null in one with an
# error (``timing.ms_rounds`` may keep the rounds measured before the error)
# and in one that was skipped.
TIMING_RESULT = ("ms_median", "ms_p10", "ms_p90", "tflops")


def make_run_id(now=None, token=None):
    """``YYYYMMDDTHHMMSSZ-xxxxxx``: the UTC start time and 6 random hex digits."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    token = token if token is not None else secrets.token_hex(3)
    return now.strftime("%Y%m%dT%H%M%SZ") + "-" + token


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_record(**values):
    """A record with every field present, ``record`` first, unknown keys refused."""
    unknown = set(values) - set(FIELDS)
    if unknown:
        raise KeyError(f"unknown record fields: {sorted(unknown)}")
    rec = {name: None for name in FIELDS}
    rec["record"] = RECORD_ID
    rec.update(values)
    rec["record"] = RECORD_ID
    return rec


def validate(rec):
    """Problems with a record, as a list of strings; empty when it is valid."""
    problems = []
    if not isinstance(rec, dict):
        return ["record is not a JSON object"]
    for name, types in FIELDS.items():
        if name not in rec:
            problems.append(f"missing field {name}")
            continue
        value = rec[name]
        # bool is an int in Python; no numeric field may be a bool.
        if isinstance(value, bool) or not isinstance(value, types):
            problems.append(f"field {name} has type {type(value).__name__}")
    for name in rec:
        if name not in FIELDS:
            problems.append(f"unknown field {name}")
    if problems:
        return problems
    if rec["record"] != RECORD_ID:
        problems.append(f"record is {rec['record']!r}, expected {RECORD_ID!r}")
    for name, value in (("run_id", rec["run_id"]),
                        ("input.distribution", rec["input"].get("distribution")),
                        ("timing.method", rec["timing"].get("method"))):
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{name} is missing or empty")
    if rec["mode"] not in MODES:
        problems.append(f"mode {rec['mode']!r} is not one of {MODES}")
    for key in ACCELERATOR_REQUIRED:
        if key not in rec["accelerator"]:
            problems.append(f"accelerator.{key} missing")
    for key in TOOLCHAIN_REQUIRED:
        if key not in rec["toolchain"]:
            problems.append(f"toolchain.{key} missing")
    for key in INPUT_REQUIRED:
        if key not in rec["input"]:
            problems.append(f"input.{key} missing")
    for key in ("id", "dims"):
        if key not in rec["shape"]:
            problems.append(f"shape.{key} missing")
    if rec["config"].get("source") not in CONFIG_SOURCES:
        problems.append(f"config.source {rec['config'].get('source')!r} is not one of {CONFIG_SOURCES}")
    if rec["error"] is not None and rec["skipped"] is not None:
        problems.append("error and skipped are both set; a record is either measured, failed or skipped")
    if rec["skipped"] is not None:
        if rec["skipped"] == "":
            problems.append("skipped is an empty string; use null for a record that was not skipped")
        for key in TIMING_RESULT:
            if rec[key] is not None:
                problems.append(f"{key} is set in a skipped record; a skipped record has no timing result")
    elif rec["error"] is None:
        for key in ("ms_median", "ms_p10", "ms_p90", "tflops", "flops"):
            if rec[key] is None:
                problems.append(f"{key} is null in a record without error")
        for key in TIMING_REQUIRED:
            if key not in rec["timing"]:
                problems.append(f"timing.{key} missing")
        if not problems:
            if not rec["ms_p10"] <= rec["ms_median"] <= rec["ms_p90"]:
                problems.append("ms_p10 <= ms_median <= ms_p90 does not hold")
            if rec["ms_median"] <= 0:
                problems.append("ms_median is not positive")
    else:
        if rec["error"] == "":
            problems.append("error is an empty string; use null for no error")
        for key in TIMING_RESULT:
            if rec[key] is not None:
                problems.append(f"{key} is set in a record with an error; a record with an error has no timing result")
    return problems


def has_error(rec):
    """True when the record failed or its accuracy check failed. A skipped
    record is not an error."""
    return rec.get("error") is not None or bool((rec.get("accuracy") or {}).get("error"))


def is_skipped(rec):
    """True when the implementation was not run for this case because it
    cannot run here (see ``skipped``), as opposed to having failed."""
    return rec.get("skipped") is not None


class InvalidRecord(ValueError):
    """A record that ``validate`` rejects."""


def check(rec):
    """Raise ``InvalidRecord`` (a ``ValueError``) when ``validate`` finds problems."""
    problems = validate(rec)
    if problems:
        raise InvalidRecord("; ".join(problems))


def dumps(rec):
    """One line of JSON, ``record`` first, no NaN or Infinity; raises
    ``InvalidRecord`` for a record that ``validate`` rejects."""
    check(rec)
    return json.dumps(rec, allow_nan=False, separators=(", ", ": "))


def is_record_line(line):
    return line.startswith('{"record": "' + RECORD_ID + '"')


def parse_lines(lines, unreadable=None):
    """Records among text lines (a JSONL file or a container log); other
    lines are skipped. A line that starts like a record but is not a JSON
    object (for example cut off when a log stream stopped) is skipped too,
    and its 1-based line number is appended to ``unreadable`` when given."""
    out = []
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not is_record_line(line):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        if isinstance(rec, dict):
            out.append(rec)
        elif unreadable is not None:
            unreadable.append(n)
    return out


def read_jsonl(path, notes=None):
    """The records of a file. When ``notes`` is given and record lines could
    not be read, one message naming the file, their count and their line
    numbers is appended to it."""
    unreadable = []
    with open(path, encoding="utf-8") as f:
        records = parse_lines(f, unreadable)
    if unreadable and notes is not None:
        shown = ", ".join(str(n) for n in unreadable[:10]) + (", ..." if len(unreadable) > 10 else "")
        notes.append(f"{path}: {len(unreadable)} record line(s) could not be read and were skipped "
                     f"(line {shown})")
    return records
