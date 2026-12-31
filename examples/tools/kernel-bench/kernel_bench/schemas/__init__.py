"""Package data only: the JSON Schema files accelbench/v1alpha1 records
(and the derived-record and step-file formats) validate against.

Shipped inside ``kernel_bench`` so the schemas travel with the package --
into a Docker image that copies only ``kernel_bench/``, into a built wheel,
and when imported from a working directory outside the source checkout
(round 3 review finding 1). Read them with ``importlib.resources``, as
``kernel_bench.record._load_schema`` does, not as a filesystem path built
from ``__file__``.
"""
