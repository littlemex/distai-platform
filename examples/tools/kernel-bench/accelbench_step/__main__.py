"""``python -m accelbench_step pyspy-sidecar --out PATH -- py-spy record ...``:
launches a ``py-spy record`` capture and writes the ``--pyspy-sidecar``
file ``accelbench_attribution``'s ``cpu-step-attribution`` extractor
needs, instead of leaving a user to write that file by hand (see
``pyspy_sidecar.py``).

    python -m accelbench_step pyspy-sidecar --out pyspy.sidecar.json -- \\
        py-spy record --pid "$TRAIN_PID" --format chrometrace -o pyspy.json

Exit status: ``py-spy``'s own exit code (this command runs it as a
subprocess and waits for it), or 2 for invalid arguments (no ``--out``,
or no ``py-spy`` command line after ``--``).
"""

import argparse
import sys

from .pyspy_sidecar import run_and_write_sidecar

EXIT_ARGS = 2


def _parser():
    p = argparse.ArgumentParser(prog="accelbench_step", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    sidecar_p = sub.add_parser(
        "pyspy-sidecar", help="run `py-spy record ...` and write its --pyspy-sidecar file")
    sidecar_p.add_argument("--out", required=True, help="the --pyspy-sidecar file path to write")
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    p = _parser()
    if "--" in argv:
        split_at = argv.index("--")
        own_argv, pyspy_argv = argv[:split_at], argv[split_at + 1:]
    else:
        own_argv, pyspy_argv = argv, []
    opts = p.parse_args(own_argv)
    if not pyspy_argv:
        p.error("the py-spy command line itself is required after `--`, for example: "
                "-- py-spy record --pid PID --format chrometrace -o pyspy.json")
        return EXIT_ARGS
    return run_and_write_sidecar(pyspy_argv, opts.out)


if __name__ == "__main__":
    sys.exit(main())
