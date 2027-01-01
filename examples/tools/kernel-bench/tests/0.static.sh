#!/usr/bin/env bash
# Static checks for examples/tools/kernel-bench (issue #167). No AWS
# credentials, no cluster, no GPU, no image build. Run from anywhere:
#   bash examples/tools/kernel-bench/tests/0.static.sh
# Needs bash (3.2 or newer), python3 with PyYAML, shellcheck, and npx (Node.js)
# for markdownlint. A missing tool fails the run; it is never skipped.
#
# These checks are written against the acceptance criteria of issue #167,
# not against any particular implementation. The few file locations they
# need are the variables in the "Layout" block below; each one can be
# overridden from the environment, and a missing file fails with a message
# naming the variable.
#
# Format of the third-party pin file (KERNEL_BENCH_PINS_FILE): tab-separated
# rows, "#" comment lines, columns
#   kind  name  repository  commit  path  sha256  file
# kind "git" (a clone at a commit; path, sha256 and file are "-") or "file"
# (one file fetched at the commit and checked against its 64-hex SHA-256).
#
# Deliberately no `set -e`: every check runs and reports, and the exit
# status says whether any of them failed. The `[[ ... ]]` / `check "..." "$?"`
# pairs pass the condition's own status on purpose, so SC2319 does not apply.
# shellcheck disable=SC2319
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_DIR="$(cd "${BASE_DIR}/../../.." && pwd)"
FAILED=0

# ---- Layout (relative to examples/tools/kernel-bench) ----------------------
# The image definition.
KERNEL_BENCH_DOCKERFILE="${KERNEL_BENCH_DOCKERFILE:-Dockerfile}"
# One hashed lock per toolchain (*.lock), at least two.
KERNEL_BENCH_REQUIREMENTS_DIR="${KERNEL_BENCH_REQUIREMENTS_DIR:-requirements}"
# Commit and per-file SHA-256 of every fetched third-party kernel source.
KERNEL_BENCH_PINS_FILE="${KERNEL_BENCH_PINS_FILE:-third_party/sources.tsv}"
# Kubernetes manifests (*.yaml, *.yml, *.tmpl); __TOKEN__ and ${VAR}
# placeholders are rendered with dummy values before parsing.
KERNEL_BENCH_MANIFEST_DIR="${KERNEL_BENCH_MANIFEST_DIR:-manifests}"
# The commit of the TLX fork the issue's measurements were taken at.
KERNEL_BENCH_TLX_COMMIT="${KERNEL_BENCH_TLX_COMMIT:-778f87ccfcab15a452b3822e9137a44a85ec79b1}"
# The one container allowed privilege escalation and Unconfined seccomp and
# AppArmor profiles, as JOB/CONTAINER: rootless BuildKit, which requests no
# GPU. Every other container must meet Pod Security "restricted".
KERNEL_BENCH_ROOTLESS_BUILD="${KERNEL_BENCH_ROOTLESS_BUILD:-kernel-bench-build/buildkit}"
export KERNEL_BENCH_DOCKERFILE KERNEL_BENCH_REQUIREMENTS_DIR KERNEL_BENCH_PINS_FILE KERNEL_BENCH_MANIFEST_DIR KERNEL_BENCH_TLX_COMMIT
export KERNEL_BENCH_ROOTLESS_BUILD
# ---------------------------------------------------------------------------

check() {
    local desc="$1" ok="$2"
    if [[ "${ok}" == "0" ]]; then
        echo "PASS: ${desc}"
    else
        echo "FAIL: ${desc}"
        FAILED=1
    fi
}

echo "=== expected files ==="
for var in KERNEL_BENCH_DOCKERFILE KERNEL_BENCH_PINS_FILE; do
    path="${!var}"
    [[ -f "${BASE_DIR}/${path}" ]]
    check "${path} exists (set ${var} if the file lives elsewhere)" "$?"
done
for var in KERNEL_BENCH_REQUIREMENTS_DIR KERNEL_BENCH_MANIFEST_DIR; do
    path="${!var}"
    [[ -d "${BASE_DIR}/${path}" ]]
    check "${path}/ exists (set ${var} if the directory lives elsewhere)" "$?"
done
for f in README.md tests/1.unit.sh; do
    [[ -f "${BASE_DIR}/${f}" ]]
    check "${f} exists" "$?"
done

echo "=== shellcheck ==="
SHELL_FILES=()
while IFS= read -r f; do SHELL_FILES+=("${f}"); done < <(find "${BASE_DIR}" -type f -name '*.sh' | sort)
if command -v shellcheck >/dev/null 2>&1; then
    shellcheck "${SHELL_FILES[@]}"
    check "shellcheck: ${#SHELL_FILES[@]} shell scripts" "$?"
else
    check "shellcheck: not installed" 1
fi

echo "=== Python files compile ==="
PY_FILES=()
while IFS= read -r f; do PY_FILES+=("${f}"); done < <(find "${BASE_DIR}" -type f -name '*.py' | sort)
if [[ ${#PY_FILES[@]} -gt 0 ]]; then
    python3 - "${PY_FILES[@]}" <<'PYEOF'
import sys
failed = False
for path in sys.argv[1:]:
    try:
        compile(open(path, encoding="utf-8").read(), path, "exec")
    except SyntaxError as e:
        print("  FAIL:", e)
        failed = True
sys.exit(1 if failed else 0)
PYEOF
    check "python: ${#PY_FILES[@]} files compile" "$?"
else
    check "python: no .py files found under ${BASE_DIR}" 1
fi

echo "=== image, requirements, pins, manifests and README ==="
# PyYAML is required: a missing parser fails the check, it does not skip it.
python3 - "${BASE_DIR}" <<'PYEOF'
import copy
import glob
import os
import re
import shlex
import sys

import yaml

base = sys.argv[1]
env = os.environ
failures = []
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
PLACEHOLDER = re.compile(r"__[A-Z0-9_]+__|\$\{[A-Za-z_][A-Za-z0-9_]*(?::?[-=?][^}]*)?\}")


def fail(msg):
    failures.append(msg)
    print("  FAIL:", msg)


def ok(msg):
    print("  ok:", msg)


def read(rel):
    path = os.path.join(base, rel)
    if not os.path.isfile(path):
        return None
    return open(path, encoding="utf-8").read()


readme = read("README.md") or ""

# 1. Dockerfile: every external image is pinned by digest; pip installs are
#    pinned; fetched sources are checked against SHA-256; the toolchain that
#    would pull a second triton is installed with --no-deps.
dockerfile_rel = env["KERNEL_BENCH_DOCKERFILE"]
dockerfile = read(dockerfile_rel)
if dockerfile is None:
    fail(f"{dockerfile_rel} missing (KERNEL_BENCH_DOCKERFILE)")
    dockerfile = ""
joined = re.sub(r"\\\n", " ", dockerfile)
args = dict(re.findall(r"^\s*ARG\s+([A-Za-z_][A-Za-z0-9_]*)=(\S+)", joined, re.M | re.I))


def resolve(ref):
    return re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", lambda m: args.get(m.group(1), m.group(0)), ref).strip("\"'")


stages = set()
froms = re.findall(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", joined, re.M | re.I)
if not froms and dockerfile:
    fail(f"{dockerfile_rel}: no FROM line")
for ref, alias in froms:
    real = resolve(ref)
    if real.lower() in stages or real == "scratch":
        ok(f"FROM {ref}: earlier stage")
    elif DIGEST.search(real) and ":latest@" not in real:
        ok(f"FROM {ref}: pinned by digest")
    else:
        fail(f"FROM {ref} -> {real}: not pinned by digest")
    if alias:
        stages.add(alias.lower())
for ref in re.findall(r"--from=(\S+)", joined):
    real = resolve(ref)
    if real.lower() in stages or real.isdigit():
        continue
    if DIGEST.search(real):
        ok(f"COPY --from={ref}: pinned by digest")
    else:
        fail(f"COPY --from={ref} -> {real}: not pinned by digest")

OPT_WITH_VALUE = {"-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--extra-index-url",
                  "-f", "--find-links", "-t", "--target", "--prefix", "--root", "--python", "-p",
                  "--platform", "--python-version", "--implementation", "--abi", "--only-binary",
                  "--no-binary", "--cache-dir", "--trusted-host"}
pip_cmds = 0
for m in re.finditer(r"\bpip3?\s+install\b([^&;|\n]*)", joined):
    pip_cmds += 1
    try:
        toks = shlex.split(m.group(1))
    except ValueError:
        toks = m.group(1).split()
    # Every install: --no-deps, so that nothing pulls a second triton; every
    # install from a lock: --require-hashes as well.
    if "--no-deps" not in toks:
        fail(f"{dockerfile_rel}: pip install without --no-deps: pip install{m.group(1)}")
    locks = [toks[i + 1] for i, t in enumerate(toks[:-1]) if t in ("-r", "--requirement")]
    if locks and "--require-hashes" not in toks:
        fail(f"{dockerfile_rel}: pip install -r {' '.join(locks)} without --require-hashes")
    skip = False
    for t in toks:
        if skip:
            skip = False
            continue
        if t.startswith("-"):
            if t in OPT_WITH_VALUE:
                skip = True
            continue
        if t.startswith(("/", ".", "$")) or t.endswith((".txt", ".whl")):
            continue
        if "==" in t:
            continue
        fail(f"{dockerfile_rel}: pip install argument {t!r} is not pinned with ==")
ok(f"{dockerfile_rel}: checked {pip_cmds} pip install commands")
if pip_cmds == 0 and dockerfile:
    fail(f"{dockerfile_rel}: no pip install (the toolchains are installed from the locks)")
pins_rel = env["KERNEL_BENCH_PINS_FILE"]
if re.search(r"sha256", joined, re.I) and os.path.basename(pins_rel) in joined:
    ok(f"{dockerfile_rel}: uses {os.path.basename(pins_rel)} and SHA-256 at build time")
else:
    fail(f"{dockerfile_rel}: does not check fetched sources against {pins_rel} with SHA-256")
# The TLX wheel build runs cmake and ninja from PATH (the fork's setup.py);
# they are installed from tlx-build.lock into the build venv, which is not
# activated, so the command that builds the wheel puts its bin on PATH.
for m in re.finditer(r"^\s*RUN\b[^\n]*\bpip\s+wheel\b[^\n]*", joined, re.M):
    venv = re.search(r"(\S+)/bin/pip\s+wheel\b", m.group(0))
    if venv and re.search(r"\bPATH=[\"']?" + re.escape(venv.group(1)) + r"/bin:", m.group(0)):
        ok(f"{dockerfile_rel}: pip wheel runs with {venv.group(1)}/bin on PATH")
    else:
        fail(f"{dockerfile_rel}: pip wheel without its venv's bin on PATH (cmake and ninja come from the lock)")
if "NVIDIA_VISIBLE_DEVICES" in re.sub(r"#.*", "", dockerfile):
    fail(f"{dockerfile_rel}: sets NVIDIA_VISIBLE_DEVICES")

# 2. Requirements: one pinned file per toolchain, every requirement ==.
req_dir = env["KERNEL_BENCH_REQUIREMENTS_DIR"]
req_files = sorted(glob.glob(os.path.join(base, req_dir, "*.lock")))
if len(req_files) >= 2:
    ok(f"{req_dir}/: {len(req_files)} requirements files (one per toolchain)")
else:
    fail(f"{req_dir}/: expected one *.lock per toolchain (at least 2), found {len(req_files)} (KERNEL_BENCH_REQUIREMENTS_DIR)")
# At least one --hash per requirement: pip --require-hashes needs them, and a
# lock without them would not pin the files.
REQ = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?==[A-Za-z0-9._+!-]+(\s*;[^#]*?)?(\s+--hash=sha256:[0-9a-f]{64})+$")
OPT_LINE = re.compile(r"^(-r|-c|--requirement|--constraint|--index-url|--extra-index-url|-f|--find-links|--only-binary|--no-binary)\b")
for path in req_files:
    rel = os.path.relpath(path, base)
    text = re.sub(r"\\\n", " ", open(path, encoding="utf-8").read())
    names = []
    for line in text.splitlines():
        s = re.sub(r"(^|\s)#.*", "", line).strip()
        if not s:
            continue
        if OPT_LINE.match(s):
            continue
        if REQ.match(s):
            names.append(re.split(r"[\[=]", s, 1)[0].lower().replace("_", "-"))
        else:
            fail(f"{rel}: not pinned with == and at least one --hash=sha256: {s}")
    if not names:
        fail(f"{rel}: no requirements")
    if "triton" in names and "fbtriton" in names:
        fail(f"{rel}: pins both triton and fbtriton in one environment")
    ok(f"{rel}: {len(names)} pinned requirements")

# 3. Third-party pins: full commit, one SHA-256 per fetched file, the TLX
#    fork at the commit of the issue's measurements, every commit named in
#    the README.
pins_text = read(pins_rel)
PIN_COLS = ("kind", "name", "repository", "commit", "path", "sha256", "file")
if pins_text is None:
    fail(f"{pins_rel} missing (KERNEL_BENCH_PINS_FILE)")
else:
    rows = []
    for n, line in enumerate(pins_text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != len(PIN_COLS):
            fail(f"{pins_rel}:{n}: {len(parts)} tab-separated columns, expected {len(PIN_COLS)}")
            continue
        rows.append((n, dict(zip(PIN_COLS, parts))))
    if not rows:
        fail(f"{pins_rel}: no pins")
    if not any(r["kind"] == "file" for _, r in rows):
        fail(f"{pins_rel}: no fetched file")
    tlx_seen = False
    for n, r in rows:
        label = f"{pins_rel}:{n} {r['name']}"
        if r["kind"] not in ("git", "file"):
            fail(f"{label}: kind {r['kind']!r} is not git or file")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", r["repository"]):
            fail(f"{label}: repository {r['repository']!r} is not OWNER/REPO")
        if re.fullmatch(r"[0-9a-f]{40}", r["commit"]):
            ok(f"{label}: {r['repository']} at {r['commit'][:12]}")
        else:
            fail(f"{label}: commit {r['commit']!r} is not a full 40-hex id")
        if r["repository"] == "facebookexperimental/triton":
            tlx_seen = True
            if r["commit"] != env["KERNEL_BENCH_TLX_COMMIT"]:
                fail(f"{label}: TLX fork at {r['commit']}, issue #167 measured {env['KERNEL_BENCH_TLX_COMMIT']} (KERNEL_BENCH_TLX_COMMIT)")
        if r["kind"] == "file":
            if not (r["path"] not in ("", "-") and re.fullmatch(r"[0-9a-f]{64}", r["sha256"])
                    and re.fullmatch(r"[A-Za-z0-9_.-]+", r["file"])):
                fail(f"{label}: file pin without a path, a 64-hex sha256 and a plain file name")
        elif (r["path"], r["sha256"], r["file"]) != ("-", "-", "-"):
            fail(f"{label}: git pin with path, sha256 or file set")
        if r["commit"] not in readme:
            fail(f"README.md does not name the pinned commit {r['commit']}")
    if not tlx_seen:
        fail(f"{pins_rel}: no facebookexperimental/triton pin")

# 4. Manifests: valid YAML after rendering placeholders; images pinned or set
#    by the README; Pod Security fields; no service account token; one-GPU
#    Job; Nsight Compute off by default.
man_dir = env["KERNEL_BENCH_MANIFEST_DIR"]
man_files = sorted(p for p in glob.glob(os.path.join(base, man_dir, "*"))
                   if p.endswith((".yaml", ".yml", ".tmpl")))
if not man_files:
    fail(f"{man_dir}/: no manifests (KERNEL_BENCH_MANIFEST_DIR)")
POD_KINDS = {"Pod", "Job", "CronJob", "Deployment", "StatefulSet", "DaemonSet", "ReplicaSet"}


def pod_spec(doc):
    kind = doc.get("kind")
    spec = doc.get("spec") or {}
    if kind == "Pod":
        return spec
    if kind == "CronJob":
        return ((spec.get("jobTemplate") or {}).get("spec") or {}).get("template", {}).get("spec") or {}
    return (spec.get("template") or {}).get("spec") or {}


def gpu_count(c):
    res = c.get("resources") or {}
    vals = [(res.get(k) or {}).get("nvidia.com/gpu") for k in ("limits", "requests")]
    vals = [int(v) for v in vals if v is not None and str(v).isdigit()]
    return max(vals) if vals else 0


# The rootless BuildKit exception must be documented in README.md on the
# line of the build Job, not merely mentioned somewhere.
rootless_job, _, rootless_container = env["KERNEL_BENCH_ROOTLESS_BUILD"].partition("/")
documented_build = bool(re.search(r"build Job[^\n]*Unconfined[^\n]*allowPrivilegeEscalation", readme))
TRUTHY = {"1", "true", "yes", "on"}


def pod_problems(doc, name):
    """Pod Security problems of one workload document: (ok messages, problems,
    GPUs requested)."""
    oks, problems = [], []
    spec = pod_spec(doc)
    psc = spec.get("securityContext") or {}
    job = (doc.get("metadata") or {}).get("name")
    if spec.get("automountServiceAccountToken") is False:
        oks.append(f"{name}: automountServiceAccountToken: false")
    else:
        problems.append(f"{name}: the service account token is mounted")
    for key in ("hostNetwork", "hostPID", "hostIPC"):
        if spec.get(key):
            problems.append(f"{name}: {key} is set")
    for v in spec.get("volumes") or []:
        if "hostPath" in v:
            problems.append(f"{name}: volume {v.get('name')} is a hostPath")
    containers = (spec.get("initContainers") or []) + (spec.get("containers") or [])
    gpus = 0
    for c in containers:
        csc = c.get("securityContext") or {}
        cname = f"{name}/{c.get('name')}"
        rootless = job == rootless_job and c.get("name") == rootless_container
        # The container's value overrides the Pod's.
        if csc.get("runAsNonRoot", psc.get("runAsNonRoot")) is True:
            oks.append(f"{cname}: runAsNonRoot")
        else:
            problems.append(f"{cname}: runAsNonRoot is not true")
        if csc.get("privileged") is True:
            problems.append(f"{cname}: privileged: true (never allowed)")
        if (csc.get("capabilities") or {}).get("add"):
            problems.append(f"{cname}: adds capabilities {csc['capabilities']['add']}")
        seccomp = (csc.get("seccompProfile") or psc.get("seccompProfile") or {}).get("type")
        escalates = csc.get("allowPrivilegeEscalation") is not False
        drops_all = "ALL" in ((csc.get("capabilities") or {}).get("drop") or [])
        if rootless:
            if gpu_count(c) != 0:
                problems.append(f"{cname}: the rootless build container requests a GPU")
            elif not documented_build:
                problems.append(f"{cname}: rootless build exception not documented on the build Job line of README.md")
            else:
                oks.append(f"{cname}: rootless BuildKit (seccomp {seccomp}, privilege escalation), no GPU, "
                           "documented in README.md")
        else:
            if seccomp == "RuntimeDefault":
                oks.append(f"{cname}: seccomp RuntimeDefault")
            else:
                problems.append(f"{cname}: seccompProfile is {seccomp!r}, not RuntimeDefault")
            if escalates:
                problems.append(f"{cname}: allowPrivilegeEscalation is not false")
            else:
                oks.append(f"{cname}: allowPrivilegeEscalation: false")
            if drops_all:
                oks.append(f"{cname}: capabilities drop ALL")
            else:
                problems.append(f"{cname}: capabilities.drop does not contain ALL")
            apparmor = (csc.get("appArmorProfile") or psc.get("appArmorProfile") or {}).get("type")
            if apparmor == "Unconfined":
                problems.append(f"{cname}: appArmorProfile Unconfined")
        command = " ".join(str(x) for x in (c.get("command") or []) + (c.get("args") or []))
        if re.search(r"(^|[\s/;&|])ncu(\s|$)", command):
            problems.append(f"{cname}: runs Nsight Compute (ncu) by default")
        for e in c.get("env") or []:
            if "NCU" in str(e.get("name", "")).upper() and str(e.get("value", "")).strip().lower() in TRUTHY:
                problems.append(f"{cname}: {e['name']}={e.get('value')} turns Nsight Compute on by default")
        gpus += gpu_count(c)
    return oks, problems, gpus


one_gpu_jobs = 0
workloads = []
for path in man_files:
    rel = os.path.relpath(path, base)
    raw = open(path, encoding="utf-8").read()
    raw_images = re.findall(r"^\s*-?\s*image:\s*[\"']?([^\"'\s]+)", raw, re.M)
    for img in raw_images:
        if PLACEHOLDER.fullmatch(img):
            name = img if img.startswith("__") else re.match(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", img).group(1)
            if name in readme:
                ok(f"{rel}: image {img} is set by README.md")
            else:
                fail(f"{rel}: image placeholder {img} is not set anywhere in README.md")
        elif DIGEST.search(img):
            ok(f"{rel}: image {img.split('@')[0]} pinned by digest")
        else:
            fail(f"{rel}: image {img} is not pinned by digest")
    rendered = PLACEHOLDER.sub("placeholder", raw)
    try:
        docs = [d for d in yaml.safe_load_all(rendered) if d]
    except yaml.YAMLError as e:
        fail(f"{rel}: invalid YAML: {e}")
        continue
    if not docs:
        fail(f"{rel}: no YAML documents")
    ok(f"{rel}: {len(docs)} valid YAML documents")
    if f"{man_dir}/{os.path.basename(path)}" not in readme:
        fail(f"{rel}: not referenced from README.md")
    for doc in docs:
        if not isinstance(doc, dict) or doc.get("kind") not in POD_KINDS:
            continue
        name = f"{rel}:{doc.get('kind')}/{(doc.get('metadata') or {}).get('name')}"
        oks, problems, gpus = pod_problems(doc, name)
        for m in oks:
            ok(m)
        for m in problems:
            fail(m)
        workloads.append((name, doc))
        if doc.get("kind") == "Job" and gpus == 1:
            one_gpu_jobs += 1
        if gpus > 1:
            fail(f"{name}: requests {gpus} GPUs; the example is a one-GPU Job")
if one_gpu_jobs:
    ok(f"{one_gpu_jobs} Job(s) request exactly one nvidia.com/gpu")
else:
    fail("no Job requests exactly one nvidia.com/gpu")

# The check above must catch a weakened workload: every mutation below of
# every GPU workload has to produce a problem.
MUTATIONS = {
    "privileged": lambda c, spec: c.setdefault("securityContext", {}).update(privileged=True),
    "allowPrivilegeEscalation": lambda c, spec: c.setdefault("securityContext", {}).update(
        allowPrivilegeEscalation=True),
    "no drop ALL": lambda c, spec: c.setdefault("securityContext", {}).pop("capabilities", None),
    "seccomp Unconfined": lambda c, spec: c.setdefault("securityContext", {}).update(
        seccompProfile={"type": "Unconfined"}),
    "hostPath": lambda c, spec: spec.setdefault("volumes", []).append({"name": "host", "hostPath": {"path": "/"}}),
    "hostPID": lambda c, spec: spec.update(hostPID=True),
    "runAsNonRoot false": lambda c, spec: c.setdefault("securityContext", {}).update(runAsNonRoot=False),
}
checked = 0
for name, doc in workloads:
    spec = pod_spec(doc)
    for i, c in enumerate(spec.get("containers") or []):
        if gpu_count(c) == 0:
            continue
        for label, mutate in MUTATIONS.items():
            weakened = copy.deepcopy(doc)
            wspec = pod_spec(weakened)
            mutate(wspec["containers"][i], wspec)
            if pod_problems(weakened, name)[1]:
                checked += 1
            else:
                fail(f"{name}/{c.get('name')}: the check does not catch {label}")
if checked:
    ok(f"the Pod Security check caught all {checked} weakened copies of the GPU workloads")
else:
    fail("no GPU workload to test the Pod Security check against")

# 5. README: required sections, Nsight Compute documented and off by default,
#    copy-pasteable command blocks.
for heading in ("prerequisites", "known issues"):
    if re.search(rf"^#+\s.*{heading}", readme, re.M | re.I):
        ok(f"README.md has a '{heading}' section")
    else:
        fail(f"README.md has no '{heading}' heading")
if re.search(r"Nsight Compute", readme) and re.search(r"performance counter", readme, re.I) \
        and re.search(r"off by default|disabled by default|not enabled by default", readme, re.I):
    ok("README.md documents Nsight Compute, the GPU performance counter permission, and that it is off by default")
else:
    fail("README.md must document Nsight Compute, the GPU performance counter permission it needs, and that it is off by default")
if "nsys-rep" in readme:
    ok("README.md names the nsys-rep report of the profile mode")
else:
    fail("README.md does not name the nsys-rep report of the profile mode")
blocks = re.findall(r"```(?:bash|sh|shell)\n(.*?)```", readme, re.S)
if not blocks:
    fail("README.md has no bash blocks")
for i, block in enumerate(blocks, 1):
    for line in block.splitlines():
        s = line.strip()
        unquoted = re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "''", s)
        if re.search(r"(^|\s)#", unquoted):
            fail(f"README bash block {i}: comment: {s}")
        if re.search(r"<[A-Za-z][A-Za-z0-9_ .-]*>", unquoted):
            fail(f"README bash block {i}: angle-bracket placeholder: {s}")
ok(f"checked {len(blocks)} README bash blocks for comments and placeholders")

# 6. No environment-specific values anywhere in the example.
patterns = {
    "12-digit account id": r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])",
    "private IPv4 address": r"\b(?:10|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b",
    "EC2 node name": r"\bip-\d+-\d+-\d+-\d+\b",
    "resource id": r"\b(?:vpc|subnet|sg|i|cr|eni|vol)-0[0-9a-f]{7,}\b",
    "ECR registry host": r"[0-9]+\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com",
}
files = [os.path.join(dp, f) for dp, _, fs in os.walk(base) if "__pycache__" not in dp for f in fs]
for path in files:
    text = open(path, encoding="utf-8", errors="replace").read()
    rel = os.path.relpath(path, base)
    for label, pat in patterns.items():
        for m in re.finditer(pat, text):
            fail(f"{rel}: {label}: {m.group(0)}")
ok(f"scanned {len(files)} files for environment-specific values")

# 7. No review-history or process-history language anywhere this project
#    controls: not which review round or finding something came from, not
#    a reviewer's own line-item numbering, not what a file "used to" say.
#    A description states the current rule and its reason alone, never
#    how or when it was found. third_party/ (code this project does not
#    control) and this script itself (whose own comments describing these
#    patterns would otherwise match them) are excluded from the scan.
review_patterns = {
    "review round/finding": r"\breview\s+(?:round|finding)s?\b",
    "adversarial review": r"\badversarial\s+review\b",
    "schema/workload worker": r"\b(?:schema|workload)\s+worker\b",
    "task's own words": r"\btask'?s\s+own\s+words\b",
    "REPORT.md/CONTRACT.md/RESULTSn": r"REPORT\.md|CONTRACT\.md|RESULTS[0-9]",
    # A bare "worker" is this project's own internal-process jargon (a
    # devbox/nocti-team Claude session, never a term this project's own
    # shipped code or docs needs on its own) -- except inside
    # tests/unit/fixtures/, whose real-vllm-pyspy.sample.json and its
    # own README.md hold an unedited, real py-spy capture of a real
    # vLLM process: vLLM's own source tree has a "worker" package
    # (vllm/v1/worker/gpu_worker.py and its siblings), so a genuine
    # stack-trace sample walks file paths naming it, often many times in
    # one capture, and fixtures/README.md's own description of that
    # file says so too. None of that is this project's own
    # process-history language, so this one pattern is skipped for
    # tests/unit/fixtures/ below (FIXTURE_EXEMPT_PATTERNS), the same way
    # third_party/ is already excluded from every pattern -- it still
    # runs on every file this project actually writes, including every
    # other pattern checked against that same fixtures directory.
    "worker (internal jargon)": r"(?<!oci-)\bworker\b",
    "a home directory path": r"/Users/[a-z0-9_-]+/",
    # A reviewer's own line-item numbering is never a stable name for a
    # rule: the word "item" or "finding" directly followed by a plain
    # number. Digits only, so an RFC's own lettered findings stay
    # untouched.
    "item N/finding N": r"\b(?:item|finding)\s+[0-9]+\b",
    "round N's / round N of/review": r"\bround\s+[0-9]+'s\b|\bround\s+[0-9]+\s+(?:of|review)\b",
    # The same round-numbering language, spelled out instead of digits
    # ("the ninth round's own ..."), which the digit-only pattern above
    # never matches.
    "spelled-out ordinal round": r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|"
                                  r"tenth|eleventh|twelfth)\s+round\b",
    "review's/(review)": r"review['\u2019]s\b|\(review\)",
    "previous version/used to": r"\bprevious\s+version\b|\bused to\b",
    "was removed/that removal": r"\bwas\s+removed\b|\bthat\s+removal\b",
    "Before <clause>, <past-tense history>": r"\bBefore\s+[\w\s]{1,60},\s*(?:[\w']+\s+){0,4}(?:was|were|had\s+been|used\s+to)\b",
    "the fix above/this fix": r"\bthe\s+fix\s+above\b|\bthis\s+fix\s+(?:must|above)\b",
    "the gap that let": r"\bthe\s+gap\s+that\s+let\b",
    "only ever saw/handled ... before": r"\bonly\s+ever\s+(?:saw|handled|accepted|supported)\b[\w\s]{0,60}\bbefore\b",
    "the exact gap ... opened": r"\bthe\s+exact\s+gap\b",
    "this list/regex/check replaced": r"\bthis\s+(?:list|regex|pattern|check|function)\s+replaced\b",
    "no longer demonstrates": r"\bno\s+longer\s+demonstrates?\b",
    "never actually run": r"\bnever\s+actually\s+run\b",
    "the EC2 runner's own filesystem": r"\bEC2\s+runner'?s?\s+own\s+filesystem\b",
    "before <arg> exists as a recognized argument": r"\bbefore\s+\S+\s+exists\s+as\s+a\s+recognized\s+(?:argument|option|flag)\b",
    "cannot ... any more": r"\bcan(?:not|'t)\s+[\w\s]{0,40}\bany\s+more\b",
    "would now be <verb>": r"\bwould\s+now\s+be\b",
    "the regression this guards against/would catch": r"\bthe\s+regression\s+(?:this|it)\s+(?:guards?\s+against|would\s+catch)\b",
    "a fix that only/stopped <verb>ing>": r"\ba\s+fix\s+that\s+(?:only\b|stopped\s+\w+ing\b)",
    "<subject> now <verb>s, describing a behaviour change": r"\b\w+\s+now\s+(?:serializes|validates|collects|reduces?|parses)\b",
    "are/is now both/also reduced": r"\b(?:are|is)\s+now\s+(?:both\s+|also\s+)?reduced\b",
    "not a new behaviour this round changes": r"\bnot\s+a\s+new\s+behaviou?r\b|\bthis\s+round\s+changes\b",
    "<thing> added for exactly this <noun>": r"\badded\s+for\s+exactly\s+this\b",
    "moved out of the early <block>": r"\bmoved\s+out\s+of\s+the\s+early\b",
    "reveal gate added for <format>": r"\breveal\s+gate\s+added\s+for\b",
    "review round|finding": r"review (?:round|finding)",
    "strict round": r"strict round",
}
review_files = [p for p in files if "/third_party/" not in p.replace(os.sep, "/")
                and not p.replace(os.sep, "/").endswith("tests/0.static.sh")]
# The one pattern named above (see its own comment) that must not run
# against a real, unedited external capture under tests/unit/fixtures/.
FIXTURE_DATA_DIR = "tests/unit/fixtures/"
FIXTURE_EXEMPT_PATTERNS = {"worker (internal jargon)"}
for path in sorted(review_files):
    text = open(path, encoding="utf-8", errors="replace").read()
    rel = os.path.relpath(path, base)
    is_fixture_data = rel.replace(os.sep, "/").startswith(FIXTURE_DATA_DIR)
    for label, pat in review_patterns.items():
        if is_fixture_data and label in FIXTURE_EXEMPT_PATTERNS:
            continue
        for m in re.finditer(pat, text, re.I):
            line_no = text.count("\n", 0, m.start()) + 1
            fail(f"{rel}:{line_no}: review-history/process language ({label}): {m.group(0)!r}")
ok(f"scanned {len(review_files)} files (excluding third_party/ and this script) for review-history/process language")

sys.exit(1 if failures else 0)
PYEOF
check "image, requirements, pins, manifests and README" "$?"

echo "=== markdownlint ==="
MD_FILES=()
while IFS= read -r f; do MD_FILES+=("${f}"); done < <(cd "${REPO_DIR}" && find examples/tools/kernel-bench -type f -name '*.md' | sort)
if command -v npx >/dev/null 2>&1; then
    (cd "${REPO_DIR}" && npx --yes markdownlint-cli2@0.24.1 "${MD_FILES[@]}")
    check "markdownlint: ${#MD_FILES[@]} Markdown files" "$?"
else
    check "markdownlint: npx not installed" 1
fi

echo "=== $([[ ${FAILED} -eq 0 ]] && echo ALL PASS || echo SOME FAILED) ==="
exit "${FAILED}"
