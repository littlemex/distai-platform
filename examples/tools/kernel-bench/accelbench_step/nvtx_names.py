"""The NVTX domain names and the steps-file schema string, both shared
between ``accelbench_step`` (the writer) and ``accelbench_attribution``
(the reader) -- a single definition each, imported by both sides, so the
two can never drift apart silently (review finding 21: these were
literals copied in three places -- ``accelbench_step/__init__.py``,
``accelbench_attribution/nsys_attribution.py`` and, for the schema
string, both ``accelbench_step/writer.py`` and
``accelbench_attribution/stepfiles.py``).

Imports nothing beyond the standard library, so importing it (including
transitively, through ``accelbench_step``) never requires NVTX bindings
or pulls in anything beyond this one module.
"""

import re

STEPS_FILE_SCHEMA = "accelbench/steps/v1alpha1"

# CONTRACT.md #2: domain names "accelbench.step" and
# "accelbench.phase.<phase>"; the message stays constant so a by-name
# summary in an NVTX-aware tool (or `nsys stats`) aggregates across every
# step/phase instead of getting one name per step number (review finding
# 10) -- the step number itself is carried only in the NVTX payload.
STEP_DOMAIN = "accelbench.step"
STEP_MESSAGE = "step"
PHASE_DOMAIN_PREFIX = "accelbench.phase."

# CONTRACT.md #2: a phase name matches [a-z][a-z0-9_]*. ``fullmatch`` (not
# ``match`` with a trailing ``$``) is required: ``$`` matches before a
# final newline, so ``re.match(r"...$", "forward\n")`` would wrongly
# accept a name carrying one (review finding 19).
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
