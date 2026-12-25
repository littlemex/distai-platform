"""Shape tables and FLOP counts.

The ``paper`` tables are the B200 tables of the TLX paper, arXiv:2605.10905
(Table 3, GEMM GB1-GB16, and Table 6, attention). The ``extra`` tables are
shapes outside those tables, so that a kernel that special-cases the
published shapes is also measured on shapes it was not tuned for. The
``smoke`` tables are small enough for any GPU of the light tier.

A shape selection is a comma-separated list of tokens. A token is a table
name (``paper``, ``extra``, ``smoke``, ``all``), the ID of a row, or explicit
dimensions: ``MxNxK`` for GEMM, ``BxHxSxD`` or ``BxHxSQxSKVxD`` for attention.
"""

from dataclasses import asdict, dataclass
from typing import Optional

PAPER = "arXiv:2605.10905"

OPS = ("gemm", "attention")
PHASES = ("fwd", "bwd")


@dataclass(frozen=True)
class GemmShape:
    id: str
    M: int
    N: int
    K: int
    table: str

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

    op = "attention"

    def dims(self):
        return {"B": self.B, "H": self.H, "S_q": self.S_q, "S_kv": self.S_kv, "D": self.D}

    def flops(self):
        return attention_flops(self.B, self.H, self.S_q, self.S_kv, self.D, self.causal, self.phase)


def _g(table, rows):
    return [GemmShape(i, m, n, k, table) for i, m, n, k in rows]


GEMM_TABLES = {
    # arXiv:2605.10905, Table 3 "GEMM shapes on B200".
    "paper": _g("paper", [
        ("GB1", 8192, 8192, 1024),
        ("GB2", 8192, 8192, 2048),
        ("GB3", 8192, 8192, 4096),
        ("GB4", 8192, 8192, 8192),
        ("GB5", 8192, 8192, 16384),
        ("GB6", 442368, 448, 192),
        ("GB7", 589824, 256, 128),
        ("GB8", 589824, 448, 192),
        ("GB9", 589824, 512, 2048),
        ("GB10", 1152, 32768, 9216),
        ("GB11", 1152, 32768, 12800),
        ("GB12", 2048, 64512, 256),
        ("GB13", 512, 4096, 64512),
        ("GB14", 2304, 1024, 32768),
        ("GB15", 2304, 1024, 63488),
        ("GB16", 2304, 1024, 65536),
    ]),
    # Not in the paper: one of each category of Table 3 with dimensions that
    # differ from every row of it, and one shape whose M and N are not a
    # multiple of 128.
    "extra": _g("extra", [
        ("GX1", 4096, 4096, 4096),
        ("GX2", 8192, 8192, 3072),
        ("GX3", 393216, 384, 192),
        ("GX4", 1536, 24576, 8192),
        ("GX5", 2304, 1024, 49152),
        ("GX6", 4000, 4000, 4000),
    ]),
    "smoke": _g("smoke", [
        ("GS1", 1024, 1024, 1024),
        ("GS2", 2048, 2048, 2048),
        ("GS3", 4096, 4096, 4096),
    ]),
}


def _a(table, rows, phase=None, causal=None):
    return [AttentionShape(i, b, h, s, s, d, table, phase, causal) for i, b, h, s, d in rows]


_PAPER_ATTN_DIMS = [(4, 48, s, 128) for s in (1024, 2048, 4096, 8192, 16384)]

ATTENTION_TABLES = {
    # arXiv:2605.10905, Table 6 "Attention shapes on B200": batch 4, 48 query
    # and 48 key/value heads, equal query and key/value lengths, head
    # dimension 128. The table lists the ABC rows (backward) as
    # "Non-Causal"; they are recorded as the table states.
    "paper": (
        _a("paper", [(f"AFC{i + 1}",) + d for i, d in enumerate(_PAPER_ATTN_DIMS)], "fwd", True)
        + _a("paper", [(f"AFN{i + 1}",) + d for i, d in enumerate(_PAPER_ATTN_DIMS)], "fwd", False)
        + _a("paper", [(f"ABC{i + 1}",) + d for i, d in enumerate(_PAPER_ATTN_DIMS)], "bwd", False)
    ),
    # Not in the paper: a sequence length that is not a power of two, other
    # batch and head counts, and head dimension 64. Phase and mask come from
    # the command line.
    "extra": _a("extra", [
        ("AX1", 4, 48, 3072, 128),
        ("AX2", 2, 32, 4096, 128),
        ("AX3", 8, 16, 2048, 128),
        ("AX4", 4, 32, 4096, 64),
    ]),
    "smoke": _a("smoke", [
        ("AS1", 2, 16, 1024, 128),
        ("AS2", 2, 16, 2048, 64),
    ]),
}

TABLE_NAMES = ("paper", "extra", "smoke")


def tables(op):
    if op == "gemm":
        return GEMM_TABLES
    if op == "attention":
        return ATTENTION_TABLES
    raise ValueError(f"unknown op {op!r}; expected one of {OPS}")


def all_rows(op):
    rows = []
    for name in TABLE_NAMES:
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
        elif key in TABLE_NAMES:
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
            row = AttentionShape(row.id, row.B, row.H, row.S_q, row.S_kv, row.D, row.table, phase, bool(causal))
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
    """The ``shape`` fields of a result record."""
    rec = {"id": shape.id, "table": shape.table, "dims": shape.dims()}
    if shape.op == "attention":
        rec["phase"] = shape.phase
        rec["causal"] = shape.causal
    if shape.table == "paper":
        rec["source"] = PAPER
    return rec


def as_dict(shape):
    return asdict(shape)
