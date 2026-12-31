"""Input distributions.

The values of the inputs change how fast a GEMM runs on the same shape
(README.md, "Known issues"), so the distribution is part of the case and is
recorded with every result. One distribution applies to every implementation
of a run. ``parse_distribution`` imports nothing; ``fill`` needs PyTorch.

Distributions, written ``NAME`` or ``NAME:PARAMS``:

- ``normal`` (default), ``normal:STD``, ``normal:MEAN,STD``: normal, default
  mean 0 and standard deviation 1.
- ``uniform``, ``uniform:LO,HI``: uniform on [LO, HI), default [-1, 1).
- ``int``, ``int:LO,HI``: integers drawn uniformly from LO to HI inclusive,
  default -8 to 8.
- ``zeros``: all zeros.

Values are drawn in float32 on the device and then rounded to the dtype of
the case.
"""

DEFAULT = "normal"
NAMES = ("normal", "uniform", "int", "zeros")


def _numbers(text, count, cast):
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != count:
        raise ValueError(f"expected {count} comma-separated numbers, got {text!r}")
    return [cast(p) for p in parts]


def parse_distribution(spec):
    """``(name, params)`` of a distribution spec; raises ValueError."""
    spec = (spec or DEFAULT).strip()
    name, _, arg = spec.partition(":")
    name = name.strip().lower()
    if name not in NAMES:
        raise ValueError(f"unknown distribution {name!r}; expected one of {NAMES}")
    if name == "normal":
        if not arg:
            mean, std = 0.0, 1.0
        elif "," in arg:
            mean, std = _numbers(arg, 2, float)
        else:
            mean, std = 0.0, float(arg)
        if not std > 0:
            raise ValueError("normal: the standard deviation must be > 0")
        return name, {"mean": mean, "std": std}
    if name == "uniform":
        lo, hi = _numbers(arg, 2, float) if arg else (-1.0, 1.0)
        if not lo < hi:
            raise ValueError("uniform: LO must be < HI")
        return name, {"low": lo, "high": hi}
    if name == "int":
        lo, hi = _numbers(arg, 2, int) if arg else (-8, 8)
        if not lo <= hi:
            raise ValueError("int: LO must be <= HI")
        return name, {"low": lo, "high": hi}
    if arg:
        raise ValueError("zeros takes no parameters")
    return name, {}


def input_record(spec, seed):
    name, params = parse_distribution(spec)
    return {"distribution": name, "params": params, "seed": seed}


def fill(shape, dtype, spec, generator, device="cuda"):
    """A new tensor of ``shape`` and ``dtype`` drawn from ``spec``."""
    import torch

    name, p = parse_distribution(spec)
    if name == "zeros":
        return torch.zeros(shape, dtype=dtype, device=device)
    if name == "normal":
        t = torch.empty(shape, dtype=torch.float32, device=device)
        t.normal_(p["mean"], p["std"], generator=generator)
    elif name == "uniform":
        t = torch.empty(shape, dtype=torch.float32, device=device)
        t.uniform_(p["low"], p["high"], generator=generator)
    else:
        t = torch.randint(p["low"], p["high"] + 1, shape, dtype=torch.int32, device=device, generator=generator)
    out = t.to(dtype)
    del t
    return out
