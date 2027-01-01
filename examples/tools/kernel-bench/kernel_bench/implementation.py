"""The implementation plug-in protocol (RFC #169 sections 1 and 3): the
shape every backend's concrete kernels take, so the engine (``runner.py``)
and the schedule/timing modules never need to know which backend they are
driving. Standard library only -- no accelerator package is imported here
or by anything this module needs, so a backend-free test (``tests/unit``,
a fake CPU backend) can subclass ``Impl`` directly.

An implementation turns a case (one shape, dtype, layout and input
distribution, with its input tensors) into a ``Prepared`` object:

- ``call()`` launches the kernel once and returns its result; this is what
  the timer repeats.
- ``outputs(result)`` maps a result to named tensors in a canonical layout
  for the accuracy check.
- ``config(with_candidates)`` says which configuration ran and who chose
  it. The runner calls it right after the implementation's own warm-up,
  before any other implementation runs, because implementations can share
  one autotuner object whose state describes only its latest run.

``autotuner()`` returns the backend-specific autotuner object of a tunable
implementation (None otherwise); the engine never looks inside it, only
passes it back to the backend's own tuning-store functions.

``available(cc)`` returns None when the implementation can run in this
toolchain on a device of compute capability ``cc``, or the reason it
cannot. Implementations that are not available are left out of the
default selection; naming one explicitly gives a record with that reason
as error.
"""


class Prepared:
    def __init__(self, call, outputs, config, impl_source=None, notes=None):
        self.call = call
        self.outputs = outputs
        self.config = config
        self.impl_source = impl_source
        self.notes = notes or {}


class Impl:
    name = ""
    op = ""
    tunable = False
    summary = ""
    # Who chooses the configuration (record.CONFIG_SOURCES).
    config_source = "internal"
    # Whether a run without --impl includes this implementation.
    selected_by_default = True

    def available(self, cc):
        return None

    def autotuner(self):
        """The autotuner object this implementation's kernel runs through, or
        None; only called when ``available`` returned None."""
        return None

    def prepare(self, case):
        raise NotImplementedError
