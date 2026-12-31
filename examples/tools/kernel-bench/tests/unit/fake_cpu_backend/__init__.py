"""A fake CPU backend (RFC #169 section 3: "the core's tests use a fake
CPU backend in a separate test package"), proving the whole bench and
compare path runs with no GPU and no accelerator package installed at
all. It is a genuinely separate package from ``kernel_bench`` (this
directory has no sibling inside ``kernel_bench/``), the same as a real
plug-in distributed on its own would be, found through the
``accelbench.backends`` entry point group (``tests/unit/
test_fake_cpu_backend.py`` registers it there for the duration of a test).

Deterministic, pure Python: each implementation's one output is a hash of
the case's own shape, distribution and seed, so two runs of the same case
agree and two different cases almost never do -- enough to exercise the
whole record/compare path with no numerics worth believing in. Nothing
here imports anything outside the standard library.
"""

import hashlib
import time

from kernel_bench.backend import Backend
from kernel_bench.implementation import Impl, Prepared

ACCELERATOR_DETAILS_SCHEMA = "fake-cpu-accelerator/1"
TOOLCHAIN_DETAILS_SCHEMA = "fake-cpu-toolchain/1"


def _digest(*parts):
    h = hashlib.sha256("|".join(str(p) for p in parts).encode())
    return int.from_bytes(h.digest()[:8], "big") / 2 ** 64


class FakeDevice:
    def sync(self):
        pass

    def free(self):
        pass

    def profiler_start(self):
        pass

    def profiler_stop(self):
        pass


class GemmCase:
    def __init__(self, shape, dtype, layout_token, dist, seed):
        self.shape, self.dtype, self.layout_token, self.dist, self.seed = shape, dtype, layout_token, dist, seed

    def layout(self):
        s = self.shape
        return {"a": {"stored": "MK", "shape": [s.M, s.K]},
                "b": {"stored": self.layout_token.upper(), "shape": [s.K, s.N]}}


class AttentionCase:
    def __init__(self, shape, dtype, layout_token, dist, seed):
        if shape.causal and shape.S_q != shape.S_kv:
            raise ValueError("causal attention with S_q != S_kv is not run")
        self.shape, self.dtype, self.layout_token, self.dist, self.seed = shape, dtype, layout_token, dist, seed

    def layout(self):
        s = self.shape
        return {"storage": self.layout_token.upper(), "q": {"shape": [s.B, s.S_q, s.H, s.D]}}


def make_case(op, shape, dtype, layout_token, dist, seed):
    return GemmCase(shape, dtype, layout_token, dist, seed) if op == "gemm" \
        else AttentionCase(shape, dtype, layout_token, dist, seed)


class _FakePlain(Impl):
    """One deterministic placeholder kernel per op; not tunable, not worth
    benchmarking, only worth exercising the plug-in protocol."""

    name = "fake-plain"
    summary = "deterministic placeholder (fake CPU backend)"

    def prepare(self, case):
        value = _digest(self.op, case.shape.id, case.dist, case.seed)

        def call():
            return value

        return Prepared(call, lambda r: {"out": r}, lambda with_candidates=False: {"source": "internal",
                                                                                     "values": None})


class FakeGemm(_FakePlain):
    op = "gemm"


class FakeAttention(_FakePlain):
    op = "attention"


REGISTRY = [FakeGemm(), FakeAttention()]


def for_op(op):
    return [i for i in REGISTRY if i.op == op]


def by_name(op, name):
    for impl in for_op(op):
        if impl.name == name:
            return impl
    names = ", ".join(i.name for i in for_op(op))
    raise KeyError(f"unknown {op} implementation {name!r}; known: {names}")


def accelerator_info(index=0):
    return {"type": "cpu", "name": "fake-cpu", "driver": "n/a", "index": index}


def toolchain_info():
    return {"name": "fake", "packages": {}}


def capability(index=0):
    return None


def _timer(call, launches):
    launches = launches or 1
    t0 = time.perf_counter()
    for _ in range(launches):
        call()
    dt_ms = (time.perf_counter() - t0) * 1e3 / launches
    return max(dt_ms, 1e-6), None


def timer(method):
    if method != "events":
        raise ValueError(f"unknown timing method {method!r}; known: events")
    return _timer


BACKEND = Backend(
    name="cpu",
    device=FakeDevice,
    accelerator_info=accelerator_info,
    toolchain_info=toolchain_info,
    capability=capability,
    implementations_for=for_op,
    by_name=by_name,
    make_case=make_case,
    timer=timer,
    timer_methods=("events",),
    accuracy_check=lambda op: None,
    details_schema_accelerator=ACCELERATOR_DETAILS_SCHEMA,
    details_schema_toolchain=TOOLCHAIN_DETAILS_SCHEMA,
)
