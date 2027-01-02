"""The NVTX domain names and the steps-file schema string, both shared
between ``accelbench_step`` (the writer) and ``accelbench_attribution``
(the reader) -- a single definition each, imported by both sides, so the
two can never drift apart silently. ``accelbench_step/__init__.py`` and
``accelbench_attribution/nsys_attribution.py`` both import the domain
names from here; ``accelbench_step/writer.py`` and
``accelbench_attribution/stepfiles.py`` both import the schema string
from here.

Imports nothing beyond the standard library, so importing it (including
transitively, through ``accelbench_step``) never requires NVTX bindings
or pulls in anything beyond this one module.
"""

import re

STEPS_FILE_SCHEMA = "accelbench/steps/v1alpha1"

# accelbench_step.paged_attention's own per-step histogram file (Issue
# #184, RFC #169 section 14): a separate schema/file from
# STEPS_FILE_SCHEMA above, not a new "kind" of steps-file line -- see
# accelbench_step/paged_attention.py's own module docstring for why.
PAGED_ATTENTION_STEP_SCHEMA = "accelbench/paged-attention-step/v1alpha1"

# Two "kind" values share PAGED_ATTENTION_STEP_SCHEMA above, both written
# by accelbench_step.paged_attention, read by accelbench_attribution.
# stepfiles.read_paged_attention_step_file (a single definition of both,
# imported by both sides, the same reason the schema string itself lives
# here): "histogram" -- one line per engine step, the per-sequence
# query/KV length histogram accelbench_step.paged_attention.
# paged_attention_step writes (the original, Issue #184 shape). "config"
# -- at most one line per writer (run_id, replica, attempt, rank), the
# attention config the kernel on that rank actually sees
# (accelbench_step.paged_attention.paged_attention_config, Issue #184's
# own follow-up): q_heads/kv_heads/head_dim/block_size, already per-rank
# after any tensor-parallel split, plus kv_cache_dtype and
# sliding_window, read from the engine's own model/cache config rather
# than guessed. nsys-step-attribution uses a matching "config" row's
# kv_heads/sliding_window for a paged_attention case_suggestion instead
# of assuming kv_heads == q_heads, whenever one is present and agrees
# with that call's own q_heads/head_dim/block_size (see
# accelbench_attribution/nsys_attribution.py's own
# _paged_attention_suggestion_from_histogram).
PAGED_ATTENTION_STEP_KIND_HISTOGRAM = "histogram"
PAGED_ATTENTION_STEP_KIND_CONFIG = "config"
PAGED_ATTENTION_STEP_KINDS = (PAGED_ATTENTION_STEP_KIND_HISTOGRAM, PAGED_ATTENTION_STEP_KIND_CONFIG)

# Domain names "accelbench.step" and "accelbench.phase.<phase>"; the
# message stays constant so a by-name summary in an NVTX-aware tool (or
# `nsys stats`) aggregates across every step/phase instead of getting one
# name per step number -- the step number itself is carried only in the
# NVTX payload.
STEP_DOMAIN = "accelbench.step"
STEP_MESSAGE = "step"
PHASE_DOMAIN_PREFIX = "accelbench.phase."

# A phase name matches [a-z][a-z0-9_]*. ``fullmatch`` (not
# ``match`` with a trailing ``$``) is required: ``$`` matches before a
# final newline, so ``re.match(r"...$", "forward\n")`` would wrongly
# accept a name carrying one.
PHASE_NAME_RE = re.compile(r"[a-z][a-z0-9_]*")


def phase_domain(name):
    """The NVTX domain for phase ``name`` (``accelbench.phase.<name>``)."""
    return PHASE_DOMAIN_PREFIX + name


def phase_name_from_domain(domain):
    """The phase name encoded in an ``accelbench.phase.<name>`` domain, or
    ``None`` when ``domain`` is not one (used by the GPU extractor reading
    domain names back out of an ``nsys`` capture)."""
    if domain.startswith(PHASE_DOMAIN_PREFIX):
        return domain[len(PHASE_DOMAIN_PREFIX):]
    return None
