"""The schema files ``kernel_bench.record`` reads must be present wherever
``kernel_bench`` itself is importable, with no sibling ``schemas/``
directory and no checkout of this repository on disk: a Docker image that
copies only the ``kernel_bench/`` directory, a wheel built from this
package, or simply a different current working directory.

This is proven here, not merely asserted, by copying only ``kernel_bench/``
(package code and its ``schemas/`` package-data subdirectory -- nothing
else: no ``tests/``, no repository root, no sibling ``schemas/``) into an
empty directory, then running a fresh Python subprocess whose
``sys.path`` holds only that copy's parent directory and whose current
working directory is a third, unrelated empty directory. If the schema
were still read through a filesystem path built from ``__file__`` and a
sibling directory (the old, pre-packaging design this guards against),
this would fail with ``FileNotFoundError`` the moment ``kernel_bench.record``
is imported.
"""

import json
import os
import shutil
import subprocess
import sys

from conftest import BASE_DIR

PACKAGE_SOURCE = BASE_DIR / "kernel_bench"


def _copy_package_only(dest_parent):
    """Copy ``kernel_bench/`` (and nothing else from this repository) into
    a new ``kernel_bench`` directory under ``dest_parent``, mirroring what
    a Dockerfile or wheel build that only ``COPY``s/packages this one
    directory would ship."""
    dest = dest_parent / "kernel_bench"
    shutil.copytree(PACKAGE_SOURCE, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dest


def _subprocess_env(package_parent):
    """The current environment, with ``PYTHONPATH`` replaced (not
    extended) by the package-only copy's parent directory, so nothing
    from this repository checkout -- in particular no ambient
    ``PYTHONPATH`` entry pointing at the real ``BASE_DIR`` -- leaks into
    the probe process and silently makes the test pass for the wrong
    reason. ``-I`` is deliberately not used on the probe itself: isolated
    mode ignores ``PYTHONPATH`` outright, which is the one setting this
    test depends on to control where ``kernel_bench`` is found."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(package_parent)
    return env


def test_schema_files_are_shipped_as_package_data_under_kernel_bench(tmp_path):
    """The schema JSON files live under ``kernel_bench/schemas/``, inside
    the package directory that would be copied or packaged, not in a
    sibling directory that a minimal image or wheel would omit."""
    schemas_dir = PACKAGE_SOURCE / "schemas"
    assert schemas_dir.is_dir(), "kernel_bench/schemas/ is missing"
    # suite-v1alpha1.json joined the other three when kernel_bench.suites
    # moved onto the same importlib.resources package-data pattern (the
    # merge of RFC #169 section 13 step 4's suite files with this round's
    # schema-packaging fix).
    for name in ("accelbench-v1alpha1.json", "derived-v1alpha1.json", "steps-v1alpha1.json", "suite-v1alpha1.json"):
        assert (schemas_dir / name).is_file(), f"{name} is not under kernel_bench/schemas/"
    sibling_schemas = BASE_DIR / "schemas"
    assert not sibling_schemas.exists(), (
        "a sibling schemas/ directory still exists next to kernel_bench/; "
        "a copy of only kernel_bench/ would not carry it"
    )


def test_import_kernel_bench_record_from_a_copy_with_no_sibling_schemas_dir(tmp_path):
    """Copy only ``kernel_bench/`` into an empty directory with no
    ``schemas/`` sibling, no ``tests/`` and no repository root, then
    import ``kernel_bench.record`` from a Python process whose
    ``sys.path`` holds only that copy's parent and whose working
    directory is a different, unrelated empty directory. The schema must
    still load: ``record.SCHEMA["title"]`` and the toolchain count in
    ``record.FIELDS`` must come back correct."""
    package_parent = tmp_path / "image-root"
    package_parent.mkdir()
    _copy_package_only(package_parent)

    elsewhere = tmp_path / "somewhere-else"
    elsewhere.mkdir()

    probe = (
        "import kernel_bench.record as record\n"
        "import json\n"
        "print(json.dumps({\n"
        "    'schema_id': record.SCHEMA_ID,\n"
        "    'schema_title': record.SCHEMA.get('title'),\n"
        "    'fields': sorted(record.FIELDS),\n"
        "}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(elsewhere),
        env=_subprocess_env(package_parent),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"importing kernel_bench.record from a package-only copy failed:\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["schema_id"] == "accelbench/v1alpha1"
    assert out["schema_title"], "record.SCHEMA has no 'title': the schema JSON did not load"
    assert "run_id" in out["fields"] and "record_id" in out["fields"]


def test_import_kernel_bench_compare_and_migrate_from_the_same_copy(tmp_path):
    """The other two CPU-only entry points that read the schema
    transitively through ``record`` -- ``compare`` (every comparison
    walks ``comparability.ROW_PATHS``, itself derived from
    ``record.SCHEMA``) and ``migrate`` -- also import cleanly from the
    same package-only copy, not only ``record`` in isolation."""
    package_parent = tmp_path / "image-root"
    package_parent.mkdir()
    _copy_package_only(package_parent)

    elsewhere = tmp_path / "somewhere-else"
    elsewhere.mkdir()

    probe = "import kernel_bench.compare, kernel_bench.migrate, kernel_bench.cli\nprint('ok')\n"
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(elsewhere),
        env=_subprocess_env(package_parent),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"importing kernel_bench.compare/migrate/cli from a package-only copy failed:\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert result.stdout.strip().splitlines()[-1] == "ok"
