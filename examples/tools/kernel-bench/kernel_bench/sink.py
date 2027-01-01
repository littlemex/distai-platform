"""Stdout and directory sinks (RFC #169 section 1's core row): where a
record goes once it is built. Standard library only."""

from . import record


class Writer:
    """Writes each record to stdout (unless quiet) and appends it to a file."""

    def __init__(self, path=None, stdout=True):
        self.path, self.stdout = path, stdout
        self.records = []

    def write(self, rec):
        line = record.dumps(rec)
        if self.stdout:
            print(line, flush=True)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        self.records.append(rec)
