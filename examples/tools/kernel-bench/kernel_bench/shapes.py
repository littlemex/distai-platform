"""Shape tables and FLOP counts.

The ``paper`` tables are the B200 tables of the TLX paper, arXiv:2605.10905
(Table 3, GEMM GB1-GB16, and Table 6, attention). The ``extra`` tables are
shapes outside those tables, so that a kernel that special-cases the
published shapes is also measured on shapes it was not tuned for. The
``smoke`` tables are small enough for any GPU of the light tier.

The tables themselves live in versioned data files, not here (RFC #169
section 13 step 4): ``kernel_bench/suites/*.json``, one per (op, table)
pair, loaded and validated by ``suites.py``. ``GEMM_TABLES``/
``ATTENTION_TABLES`` below are exactly what they always were -- a dict of
table name to a list of this module's own dataclass instances -- just
built from those files instead of inline literals.

A shape selection is a comma-separated list of tokens. A token is a table
name (``paper``, ``extra``, ``smoke``, ``all``), the ID of a row, or explicit
dimensions: ``MxNxK`` for GEMM, ``BxHxSxD`` or ``BxHxSQxSKVxD`` for attention.
``paged_attention`` (Issue #184) has no explicit-dimensions token: its case
has a per-sequence query/KV length list, not a single uniform ``S``, so
there is no short ``AxBxCxD`` form for it -- a table name or a row ID is the
only way to select it.
"""

from dataclasses import dataclass, field
from typing import Optional, Tuple

from . import suites
from .paged_kv import PAGED_ATTENTION_FLOPS_CONVENTION, paged_attention_flops

PAPER = "arXiv:2605.10905"

OPS = ("gemm", "attention", "paged_attention")
PHASES = ("fwd", "bwd")


@dataclass(frozen=True)
class GemmShape:
    id: str
    M: int
    N: int
    K: int
    table: str
    # This row's own origin (RFC #169 sections 4, 14 and 13 step 4): the
    # same shape as a result record's own origin field ({run_id, replica,
    # attempt, rank, step, phase, kernel_name, profile_sha256}, unknown
    # members omitted) -- a full object, so a step or a kernel_name within
    # one run can be named, not only the run itself. None for every row
    # built outside a suite file (--shapes MxNxK). ``compare=False``: this
    # field must never gate equality or membership in ``resolve()``'s own
    # duplicate-removal set -- a dict is unhashable to begin with, and
    # origin never affects a shape's identity (``shape_key``/``case_id``)
    # either, so two rows that differ only in where they came from are
    # still the same row.
    origin: Optional[dict] = field(default=None, compare=False)
    # The suite file's own citation for this table (its "source" field,
    # e.g. an arXiv id), or None for a table that does not have one (an
    # explicit --shapes MxNxK token builds a GemmShape directly, with no
    # suite file at all, so this stays None there too). Not compared/
    # hashed, for the same reason as origin: two otherwise-identical rows
    # are still the same row regardless of which file's citation they
    # happened to carry.
    source: Optional[str] = field(default=None, compare=False)

    op = "gemm"

    def dims(self):
        return {"M": self.M, "N": self.N, "K": self.K}

    def flops(self):
        return gemm_flops(self.M, self.N, self.K)


@dataclass(frozen=True)
class AttentionShape:
    id: str
    B: int
    H: int
    S_q: int
    S_kv: int
    D: int
    table: str
    # None for rows that take the phase and the mask from the command line.
    phase: Optional[str] = None
    causal: Optional[bool] = None
    # Not compared/hashed -- see ``GemmShape.origin``.
    origin: Optional[dict] = field(default=None, compare=False)
    # The suite file's own citation for this table -- see ``GemmShape.source``.
    source: Optional[str] = field(default=None, compare=False)

    op = "attention"

    def dims(self):
        return {"B": self.B, "H": self.H, "S_q": self.S_q, "S_kv": self.S_kv, "D": self.D}

    def flops(self):
        return attention_flops(self.B, self.H, self.S_q, self.S_kv, self.D, self.causal, self.phase)


@dataclass(frozen=True)
class PagedAttentionShape:
    """One paged, variable-length attention call (Issue #184): a batch of
    ``num_sequences`` sequences sharing one paged KV cache of
    ``block_size``-token blocks, each sequence with its own query length
    (``q_lens[i]``, the new tokens this call processes) and KV length
    (``kv_lens[i]``, the total context -- earlier tokens plus these new
    ones -- it attends to), distinct query and KV head counts (GQA:
    ``kv_heads`` must divide ``q_heads``), one head dimension (``D``, the
    same name attention's own dense case uses), one causal flag and an
    optional sliding window in tokens. No ``phase``/backward: unlike the
    dense ``attention`` op, a paged-attention backward pass (training,
    not serving, where KV pages do not exist) is out of this issue's
    scope.

    ``q_lens``/``kv_lens`` are tuples, not lists: a frozen dataclass's own
    instances must be hashable (``shapes.resolve``'s own duplicate-removal
    set), which a list field would break."""

    id: str
    num_sequences: int
    q_heads: int
    kv_heads: int
    D: int
    block_size: int
    causal: bool
    sliding_window: Optional[int]
    q_lens: Tuple[int, ...]
    kv_lens: Tuple[int, ...]
    table: str
    # Not compared/hashed -- see GemmShape.origin.
    origin: Optional[dict] = field(default=None, compare=False)
    # The suite file's own citation for this table -- see GemmShape.source.
    source: Optional[str] = field(default=None, compare=False)

    op = "paged_attention"

    def dims(self):
        return {"num_sequences": self.num_sequences, "q_heads": self.q_heads, "kv_heads": self.kv_heads,
                "D": self.D, "block_size": self.block_size}

    def flops(self):
        return paged_attention_flops(self.q_lens, self.kv_lens, self.q_heads, self.D, self.causal,
                                      self.sliding_window)


# Lazy, not built at import time: a plain module-level assignment would
# raise the moment anything imported kernel_bench.shapes at all -- which
# cli.py does unconditionally, so `compare`/`migrate` (neither of which
# ever selects a shape) would crash on a suite-file problem that has
# nothing to do with either mode. Built, and cached, on first actual use
# instead -- `GEMM_TABLES`/`ATTENTION_TABLES`/`PAGED_ATTENTION_TABLES`
# stay directly indexable module attributes (module `__getattr__`, PEP
# 562) for every existing caller that reads them that way.
_GEMM_TABLES_CACHE = None
_ATTENTION_TABLES_CACHE = None
_PAGED_ATTENTION_TABLES_CACHE = None


def _gemm_tables():
    global _GEMM_TABLES_CACHE
    if _GEMM_TABLES_CACHE is None:
        _GEMM_TABLES_CACHE = suites.gemm_tables(GemmShape)
    return _GEMM_TABLES_CACHE


def _attention_tables():
    global _ATTENTION_TABLES_CACHE
    if _ATTENTION_TABLES_CACHE is None:
        _ATTENTION_TABLES_CACHE = suites.attention_tables(AttentionShape)
    return _ATTENTION_TABLES_CACHE


def _paged_attention_tables():
    global _PAGED_ATTENTION_TABLES_CACHE
    if _PAGED_ATTENTION_TABLES_CACHE is None:
        _PAGED_ATTENTION_TABLES_CACHE = suites.paged_attention_tables(PagedAttentionShape)
    return _PAGED_ATTENTION_TABLES_CACHE


def __getattr__(name):
    if name == "GEMM_TABLES":
        return _gemm_tables()
    if name == "ATTENTION_TABLES":
        return _attention_tables()
    if name == "PAGED_ATTENTION_TABLES":
        return _paged_attention_tables()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def tables(op):
    if op == "gemm":
        return _gemm_tables()
    if op == "attention":
        return _attention_tables()
    if op == "paged_attention":
        return _paged_attention_tables()
    raise ValueError(f"unknown op {op!r}; expected one of {OPS}")


def table_names(op):
    """Every table name a suite file defines for ``op``: a new suite file
    is selectable by its own table name with no code change here, because
    this just asks ``suites.py`` what it loaded, rather than keeping a
    second, hand-maintained list of table names here too."""
    return suites.table_names(op)


def all_rows(op):
    rows = []
    for name in table_names(op):
        rows.extend(tables(op)[name])
    return rows


def _explicit(op, token):
    parts = token.lower().split("x")
    if not all(p.isdigit() and int(p) > 0 for p in parts):
        return None
    dims = [int(p) for p in parts]
    if op == "gemm" and len(dims) == 3:
        return GemmShape("custom-" + token.lower(), dims[0], dims[1], dims[2], "custom")
    if op == "attention" and len(dims) in (4, 5):
        b, h = dims[0], dims[1]
        s_q, s_kv = (dims[2], dims[2]) if len(dims) == 4 else (dims[2], dims[3])
        return AttentionShape("custom-" + token.lower(), b, h, s_q, s_kv, dims[-1], "custom")
    return None


def resolve(op, spec, phase="fwd", causal=False):
    """The shapes a selection names, in order and without duplicates.

    Attention rows of the paper keep the phase and mask of the paper; every
    other attention row gets ``phase`` and ``causal``.
    """
    if phase not in PHASES:
        raise ValueError(f"unknown phase {phase!r}; expected one of {PHASES}")
    by_id = {row.id.lower(): row for row in all_rows(op)}
    out = []
    for token in (t.strip() for t in spec.split(",")):
        if not token:
            continue
        key = token.lower()
        if key == "all":
            rows = all_rows(op)
        elif key in table_names(op):
            rows = list(tables(op)[key])
        elif key in by_id:
            rows = [by_id[key]]
        else:
            row = _explicit(op, token)
            if row is None:
                raise ValueError(f"unknown {op} shape {token!r}: not a table name, a row ID or explicit dimensions")
            rows = [row]
        out.extend(rows)
    if not out:
        raise ValueError("the shape selection is empty")
    seen, result = set(), []
    for row in out:
        if op == "attention" and row.phase is None:
            row = AttentionShape(row.id, row.B, row.H, row.S_q, row.S_kv, row.D, row.table, phase, bool(causal),
                                 row.origin, row.source)
        if row in seen:
            continue
        seen.add(row)
        result.append(row)
    return result


def gemm_flops(m, n, k):
    """Multiply-adds counted as two operations: 2 * M * N * K."""
    return 2 * m * n * k


ATTENTION_FLOPS_CONVENTION = (
    "forward 4*B*H*S_q*S_kv*D (two matrix products), halved when causal; "
    "backward 2.5 times the forward count"
)
GEMM_FLOPS_CONVENTION = "2*M*N*K"


def attention_flops(b, h, s_q, s_kv, d, causal, phase):
    """FLOPs of one attention call, with the convention FlashAttention and the
    TLX paper use: the causal mask halves the work, and the backward pass is
    2.5 times the forward pass."""
    if phase not in PHASES:
        raise ValueError(f"unknown phase {phase!r}")
    fwd = 4 * b * h * s_q * s_kv * d
    if causal:
        fwd = fwd // 2
    # Integer arithmetic: 2.5 * fwd as a float loses digits above 2**53.
    return fwd if phase == "fwd" else fwd * 5 // 2


def shape_record(shape):
    """The ``shape`` fields of a result record. ``source`` is the suite
    file's own citation for this table (its own ``source`` field,
    threaded through by ``suites.gemm_tables``/``attention_tables``), not
    a constant keyed off the table name: hardcoding ``shapes.PAPER`` for
    ``table == "paper"`` only would leave an external suite file's own
    ``source`` field unreachable, and would still duplicate the paper
    table's own citation, which this field already carries as
    ``PAPER``."""
    rec = {"id": shape.id, "table": shape.table, "dims": shape.dims()}
    if shape.op == "attention":
        rec["phase"] = shape.phase
        rec["causal"] = shape.causal
    if shape.op == "paged_attention":
        rec["causal"] = shape.causal
        rec["sliding_window"] = shape.sliding_window
        rec["seq_lens"] = {"q": list(shape.q_lens), "kv": list(shape.kv_lens)}
    if shape.source is not None:
        rec["source"] = shape.source
    return rec
