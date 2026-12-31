"""``fill`` (review finding 9): builds the actual input tensor on the GPU
from a distribution spec the core already parsed (``kernel_bench.inputs.
parse_distribution``). This needs PyTorch, which is why it is here and not
next to ``parse_distribution``/``input_record`` in the core module."""

from ...inputs import parse_distribution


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
