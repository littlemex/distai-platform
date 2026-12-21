#!/usr/bin/env bash
# Static checks for examples/tools/gpu-debug (issue #81). No AWS credentials,
# no cluster, no GPU, no image build. From the root of a clone:
#   bash examples/tools/gpu-debug/tests/0.static.sh
# Requires bash, python3 with PyYAML, shellcheck, and npx (Node.js) for
# markdownlint. A missing tool fails the run.
# Deliberately no `set -e`: every check runs and reports, and the exit status
# says whether any of them failed.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_DIR="$(cd "${BASE_DIR}/../../.." && pwd)"
FAILED=0

check() {
    local desc="$1" ok="$2"
    if [[ "${ok}" == "0" ]]; then
        echo "PASS: ${desc}"
    else
        echo "FAIL: ${desc}"
        FAILED=1
    fi
}

echo "=== shellcheck ==="
if command -v shellcheck >/dev/null 2>&1; then
    shellcheck "${BASE_DIR}/tests/0.static.sh"
    check "shellcheck: tests/0.static.sh" "$?"
else
    check "shellcheck: not installed" 1
fi

echo "=== Dockerfile, manifests and README agree ==="
# PyYAML is required: a missing parser must fail the check, not skip it.
python3 - "${BASE_DIR}" "${REPO_DIR}" <<'PYEOF'
import os
import re
import sys

import yaml

base, repo = sys.argv[1:]
failures = []


def fail(msg):
    failures.append(msg)
    print("  FAIL:", msg)


def ok(msg):
    print("  ok:", msg)


dockerfile = open(os.path.join(base, "Dockerfile"), encoding="utf-8").read()
readme = open(os.path.join(base, "README.md"), encoding="utf-8").read()
note_path = os.path.join(repo, "docs", "design-notes", "lldb-gpu-debugging.md")
note = open(note_path, encoding="utf-8").read()

# 1. Every base image is pinned by digest; no "latest" anywhere.
image_args = re.findall(r"^ARG (\w+_IMAGE)=(\S+)$", dockerfile, re.M)
if len(image_args) != 2:
    fail(f"expected 2 *_IMAGE build args, found {len(image_args)}")
for name, ref in image_args:
    if re.search(r"@sha256:[0-9a-f]{64}$", ref) and ":latest" not in ref:
        ok(f"{name} pinned by digest")
    else:
        fail(f"{name}={ref} is not pinned by digest")
froms = re.findall(r"^FROM (\S+)", dockerfile, re.M)
if froms == ["${CUDA_DEVEL_IMAGE}", "${RUNTIME_IMAGE}"]:
    ok("both stages start FROM a pinned build arg")
else:
    fail(f"unexpected FROM lines: {froms}")

# 2. One fork commit, the same in the Dockerfile (both stages), README and
#    the design note.
commits = set(re.findall(r"^ARG LLVM_FORK_COMMIT=([0-9a-f]+)$", dockerfile, re.M))
if len(commits) == 1 and len(next(iter(commits))) == 40:
    commit = next(iter(commits))
    ok(f"LLVM_FORK_COMMIT is one full SHA ({commit[:12]})")
    for label, text in (("README.md", readme), ("design note", note)):
        if commit in text:
            ok(f"{label} names the same commit")
        else:
            fail(f"{label} does not name commit {commit}")
        # No link into the fork at any other commit.
        others = sorted(set(re.findall(r"clayborg/llvm-project/(?:tree|blob)/([0-9a-f]{7,40})", text)) - {commit})
        if others:
            fail(f"{label} links the fork at other commits: {others}")
        else:
            ok(f"{label} links the fork at the pinned commit only")
    # The image tag of step 1 names the same commit.
    tags = re.findall(r"^export IMAGE_TAG=(\S+)$", readme, re.M)
    if len(tags) == 1 and tags[0].startswith(f"lldb-{commit[:8]}"):
        ok(f"IMAGE_TAG {tags[0]} names the pinned commit")
    else:
        fail(f"IMAGE_TAG {tags} does not start with lldb-{commit[:8]}")
else:
    fail(f"LLVM_FORK_COMMIT values: {commits}")
stages = dockerfile.split("\nFROM ")[1:]
if len(stages) == 2 and all(re.search(r"^ARG LLVM_FORK_COMMIT$", st, re.M) for st in stages) \
        and re.search(r"^ARG LLVM_FORK_COMMIT=", dockerfile.split("\nFROM ")[0], re.M):
    ok("LLVM_FORK_COMMIT has its value before the first FROM and is declared in both stages")
else:
    fail("LLVM_FORK_COMMIT is not declared once before the first FROM and in both stages")
if re.findall(r"^USER (\S+)$", stages[-1] if stages else "", re.M) == ["1000:1000"]:
    ok("runtime stage runs as USER 1000:1000")
else:
    fail("runtime stage does not set USER 1000:1000")
if "clayborg/llvm-project.git" in dockerfile and "meta-nvidia" in readme:
    ok("fork repository in the Dockerfile and branch in the README")
else:
    fail("fork repository or branch missing")

# 3. Build options the example depends on, and the guard that LLDB starts in
#    the runtime stage (a missing shared library, such as libpanel, fails
#    the build instead of the first lldb run in a Pod).
for flag in ("-DLLDB_ENABLE_NVGPU_PLUGIN=ON", "-DLLDB_ENABLE_PYTHON=ON",
             "-DCMAKE_BUILD_TYPE=Release", "-DLLDB_ENABLE_CURSES=ON"):
    if flag in dockerfile:
        ok(f"cmake {flag}")
    else:
        fail(f"cmake option {flag} missing")
runtime = dockerfile.split("AS runtime", 1)[-1]
if "ldd " in runtime and "not found" in runtime and "lldb --version" in runtime and "import lldb" in runtime:
    ok("runtime stage checks ldd, lldb --version and import lldb")
else:
    fail("runtime stage does not check that lldb starts")

# 4. The image must not expose every GPU of a node to a Pod that requests none.
if re.search(r"NVIDIA_VISIBLE_DEVICES", dockerfile.replace("sets no NVIDIA_VISIBLE_DEVICES", "")):
    fail("Dockerfile sets NVIDIA_VISIBLE_DEVICES")
else:
    ok("Dockerfile does not set NVIDIA_VISIBLE_DEVICES")

# 5. Manifests: render the tokens the README's sed commands replace; each is
#    valid YAML with no token left; images are the built image only.
tokens_in_readme = set(re.findall(r"s\|(__[A-Z_]+__)\|", readme))
values = {"__PUSH_IMAGE__": "registry.example/gpu-debug:test",
          "__IMAGE__": "registry.example/gpu-debug@sha256:" + "0" * 64,
          "__NAMESPACE__": "gpu-debug",
          "__BUILD_NODEPOOL__": "build-pool", "__GPU_NODEPOOL__": "gpu-pool"}
manifest_dir = os.path.join(base, "manifests")
docs = {}
for name in sorted(os.listdir(manifest_dir)):
    text = open(os.path.join(manifest_dir, name), encoding="utf-8").read()
    used = set(re.findall(r"__[A-Z_]+__", text))
    missing = used - tokens_in_readme
    if missing:
        fail(f"{name}: tokens {sorted(missing)} are not replaced by any sed command in README.md")
    for tok, val in values.items():
        text = text.replace(tok, val)
    if re.search(r"__[A-Z_]+__", text):
        fail(f"{name}: unknown token left after rendering")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        fail(f"{name}: invalid YAML: {e}")
        continue
    docs[name] = doc
    if f"manifests/{name}" in readme:
        ok(f"{name}: valid YAML, used in README.md")
    else:
        fail(f"{name}: not referenced from README.md")


def pod_spec(doc):
    if doc.get("kind") == "Job":
        return doc["spec"]["template"]["spec"]
    return doc.get("spec", {})


for name, doc in docs.items():
    if doc.get("kind") not in ("Pod", "Job"):
        continue
    for c in pod_spec(doc).get("containers", []):
        img = c.get("image", "")
        if img == values["__IMAGE__"] or re.search(r"@sha256:[0-9a-f]{64}$", img):
            ok(f"{name}/{c['name']}: image pinned or the built image")
        else:
            fail(f"{name}/{c['name']}: image {img} not pinned by digest")

# The build pushes by tag; every Pod and kubectl debug run the pushed image
# by the digest that step 2 looks up.
for name in sorted(os.listdir(manifest_dir)):
    text = open(os.path.join(manifest_dir, name), encoding="utf-8").read()
    if docs.get(name, {}).get("kind") not in ("Pod", "Job"):
        continue
    want, other = ("__PUSH_IMAGE__", "__IMAGE__") if name == "build-job.yaml" else ("__IMAGE__", "__PUSH_IMAGE__")
    if want in text and other not in text:
        ok(f"{name}: uses {want} only")
    else:
        fail(f"{name}: should use {want} and not {other}")
for needle in (': "${IMAGE_DIGEST:?}"', "export IMAGE_REF=${REGISTRY:?}/${ECR_REPOSITORY:?}@${IMAGE_DIGEST:?}",
               '--image="${IMAGE_REF:?}"', 's|__IMAGE__|${IMAGE_REF:-}|g', 's|__PUSH_IMAGE__|${IMAGE:?}|g'):
    if needle in readme:
        ok(f"README.md: {needle}")
    else:
        fail(f"README.md does not contain {needle}")

# The namespace is created only when missing and deleted only when it is the
# example's own; the build has a deadline of its own.
create_ns = 'kubectl get namespace "${NAMESPACE:?}" >/dev/null 2>&1 || render manifests/00-namespace.yaml | kubectl create -f -'
delete_ns = ('owner=$(kubectl get namespace "${NAMESPACE:?}" -o jsonpath=\'{.metadata.labels.app\\.kubernetes\\.io/name}\') '
             '&& [ "$owner" = gpu-debug ] && kubectl delete namespace "$NAMESPACE"')
if readme.count(create_ns) == 2 and readme.count(delete_ns) == 2 and "kubectl delete namespace \"$NAMESPACE\" --ignore-not-found" not in readme \
        and "| kubectl apply -f -\n" not in readme.replace('-n "$NAMESPACE" apply -f -', ""):
    ok("README.md creates the namespace only when missing and deletes only its own")
else:
    fail("README.md namespace create/delete is not guarded in step 2, step 6 and the interactive section")
job = docs.get("build-job.yaml", {})
if job.get("spec", {}).get("activeDeadlineSeconds"):
    ok(f"build-job.yaml has activeDeadlineSeconds {job['spec']['activeDeadlineSeconds']}")
else:
    fail("build-job.yaml has no activeDeadlineSeconds")

reader = pod_spec(docs.get("core-reader-pod.yaml", {}))
reader_limits = [c.get("resources", {}) for c in reader.get("containers", [])]
if reader and not reader.get("tolerations") and "nvidia.com/gpu" not in str(reader_limits):
    ok("core-reader-pod.yaml requests no GPU and tolerates no GPU taint")
else:
    fail("core-reader-pod.yaml must run without a GPU")

core = pod_spec(docs.get("core-gpu-pod.yaml", {}))
env = {e["name"]: e.get("value") for c in core.get("containers", []) for e in c.get("env", [])}
if env.get("CUDA_ENABLE_COREDUMP_ON_EXCEPTION") == "1" and env.get("CUDA_COREDUMP_FILE", "").startswith("/cores/"):
    ok("core-gpu-pod.yaml turns GPU core dumps on and writes them under /cores")
else:
    fail("core-gpu-pod.yaml does not set the GPU core dump variables")
if "CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION" in env:
    fail("core-gpu-pod.yaml sets CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION (hides the failure)")

# 5b. No service account token in any Pod; the three Pods meet Pod Security
#     "restricted" (the build Job cannot: rootless BuildKit needs Unconfined).
for name, doc in docs.items():
    if doc.get("kind") not in ("Pod", "Job"):
        continue
    spec = pod_spec(doc)
    if spec.get("automountServiceAccountToken") is False:
        ok(f"{name}: automountServiceAccountToken: false")
    else:
        fail(f"{name}: the service account token is mounted")
    if doc.get("kind") != "Pod":
        continue
    psc = spec.get("securityContext", {})
    good = (psc.get("runAsNonRoot") is True and isinstance(psc.get("runAsUser"), int) and psc["runAsUser"] > 0
            and psc.get("seccompProfile", {}).get("type") == "RuntimeDefault")
    for c in spec.get("containers", []):
        csc = c.get("securityContext", {})
        good = good and csc.get("allowPrivilegeEscalation") is False and csc.get("capabilities", {}).get("drop") == ["ALL"] \
            and not csc.get("capabilities", {}).get("add") and not csc.get("privileged")
    if good:
        ok(f"{name}: Pod Security restricted security context")
    else:
        fail(f"{name}: security context does not meet Pod Security restricted")

# 6. The build context the Job mounts is exactly the Dockerfile plus src/.
job = pod_spec(docs.get("build-job.yaml", {}))
items = []
for v in job.get("volumes", []):
    if v.get("configMap", {}).get("name") == "gpu-debug-build-context":
        items = sorted(i["path"] for i in v["configMap"]["items"])
expected = sorted(["Dockerfile"] + [f"src/{f}" for f in os.listdir(os.path.join(base, "src"))])
if items == expected:
    ok("build-job.yaml mounts exactly Dockerfile and src/*")
else:
    fail(f"build context items {items} != {expected}")
if "COPY src/" not in dockerfile:
    fail("Dockerfile does not COPY src/")

# 7. README command blocks are copy-pasteable: no comment lines, no
#    angle-bracket placeholders.
blocks = re.findall(r"```bash\n(.*?)```", readme, re.S)
if not blocks:
    fail("README.md has no bash blocks")
for i, block in enumerate(blocks, 1):
    for line in block.splitlines():
        s = line.strip()
        if s.startswith("#"):
            fail(f"README bash block {i}: comment line: {s}")
        if re.search(r"<[A-Za-z][A-Za-z0-9_ -]*>", s):
            fail(f"README bash block {i}: placeholder: {s}")
ok(f"checked {len(blocks)} README bash blocks for comments and placeholders")
commands = "\n".join(blocks)
if "--profile=restricted" in commands and not re.search(r"--profile=(general|sysadmin|netadmin)", commands):
    ok("kubectl debug uses --profile=restricted")
else:
    fail("kubectl debug must use --profile=restricted")
if "--docker-password" in commands or "--from-file=.dockerconfigjson=/dev/stdin" not in commands:
    fail("the registry token must reach kubectl on stdin, not in argv")
else:
    ok("the registry token is passed on stdin")

# 8. No environment-specific values in the shipped files.
patterns = {
    "12-digit account id": r"(?<![0-9a-f])[0-9]{12}(?![0-9a-f])",
    "private IPv4 address": r"\b(?:10|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b",
    "EC2 node name": r"\bip-\d+-\d+-\d+-\d+\b",
    "resource id": r"\b(?:vpc|subnet|sg|i|cr)-0[0-9a-f]{8,}\b",
    "ECR registry host": r"\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com",
}
files = [os.path.join(dp, f) for dp, _, fs in os.walk(base) for f in fs] + [note_path]
for path in files:
    text = open(path, encoding="utf-8", errors="replace").read()
    rel = os.path.relpath(path, repo)
    for label, pat in patterns.items():
        for m in re.finditer(pat, text):
            fail(f"{rel}: {label}: {m.group(0)}")
ok(f"scanned {len(files)} files for environment-specific values")

sys.exit(1 if failures else 0)
PYEOF
check "Dockerfile, manifests, README and design note are consistent" "$?"

echo "=== markdownlint ==="
if command -v npx >/dev/null 2>&1; then
    (cd "${REPO_DIR}" && npx --yes markdownlint-cli2@0.24.1 \
        "examples/tools/gpu-debug/README.md" "docs/design-notes/lldb-gpu-debugging.md")
    check "markdownlint: README.md, docs/design-notes/lldb-gpu-debugging.md" "$?"
else
    check "markdownlint: npx not installed" 1
fi

echo "=== $([[ ${FAILED} -eq 0 ]] && echo ALL PASS || echo SOME FAILED) ==="
exit "${FAILED}"
