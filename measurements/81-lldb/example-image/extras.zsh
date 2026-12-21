export PATH=${KUBECTL_DIR}:$PATH KUBECONFIG=${KUBECONFIG} AWS_PROFILE=default
cd ${REPO_CLONE}
source ${FIRST_BLOCK}
export NAMESPACE=gpu-debug-extra
setopt verbose
render manifests/00-namespace.yaml | kubectl apply -f -
kubectl label namespace "$NAMESPACE" pod-security.kubernetes.io/enforce=restricted --overwrite
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
render manifests/target-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core pod/gpu-debug-target --timeout=15m
kubectl -n "$NAMESPACE" exec gpu-debug-core -- id
unsetopt verbose; echo '[README interactive line, exception session, run by expect]'; expect $(dirname "$0")/interactive.exp "$NAMESPACE" exception; setopt verbose
kubectl -n "$NAMESPACE" exec gpu-debug-core -- illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- env CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION=0 CUDA_COREDUMP_FILE=/cores/cpu0.nvcudmp illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- env -u CUDA_ENABLE_COREDUMP_ON_EXCEPTION -u CUDA_COREDUMP_FILE illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- env CUDA_COREDUMP_FILE=/cores/core.%h.%p.nvcudmp illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- ls -l /cores
kubectl -n "$NAMESPACE" exec gpu-debug-core -- bash -c 'cat /proc/sys/kernel/core_pattern; ulimit -c 0; ulimit -c; illegal-address-debug; echo "exit=$?"'
kubectl -n "$NAMESPACE" exec gpu-debug-core -- bash -c 'lldb -b -o "run" illegal-address-debug 2>&1 | tail -n 3'
kubectl -n "$NAMESPACE" exec gpu-debug-target -c app -- bash -c 'echo "NVIDIA_VISIBLE_DEVICES=${NVIDIA_VISIBLE_DEVICES:0:4}..."; ls /dev/nvidia* | head -n 3'
kubectl -n "$NAMESPACE" debug gpu-debug-target --target=app --profile=restricted --image="$IMAGE" --container=lldb --attach=false -- sleep 3600
until kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath='{.status.ephemeralContainerStatuses[0].state.running.startedAt}' | grep -q .; do sleep 5; done
kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath='{.spec.ephemeralContainers[0].securityContext}{"\n"}'
kubectl -n "$NAMESPACE" exec gpu-debug-target -c lldb -- bash -c 'id; echo "NVIDIA_VISIBLE_DEVICES=${NVIDIA_VISIBLE_DEVICES:-unset}"; ls /dev/nvidia* 2>&1 | head -n 1; ldconfig -p | grep -c -E "libcuda|libcudadebugger" || true'
kubectl -n "$NAMESPACE" exec gpu-debug-target -c lldb -- bash -c 'pid=$(pgrep -x gpu-heartbeat); lldb -b -o "target create /proc/$pid/exe" -o "process attach -p $pid" -o "thread backtrace 1" -o "detach" 2>&1 | grep -E "frame #[0-9]+:" | head -n 4'
for i in 1 2 3 4 5; do kubectl -n "$NAMESPACE" exec gpu-debug-target -c lldb -- bash -c 'pid=$(pgrep -x gpu-heartbeat); lldb -b -o "script import time" -o "target create /proc/$pid/exe" -o "target modules search-paths add / /proc/$pid/root/" -o "script t0=time.monotonic()" -o "process attach -p $pid" -o "thread backtrace all" -o "detach" -o "script print(\"attach_to_detach_s=%.3f\" % (time.monotonic()-t0))"' 2>&1 | grep "^attach_to_detach_s="; sleep 5; done
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app | grep launches_per_s | sort -t= -k3 -n | head -n 7
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app --tail=2
for i in 1 2; do kubectl -n "$NAMESPACE" create configmap gpu-debug-build-context --from-file=Dockerfile --from-file=src/ --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -; done
ECR_TOKEN=$(aws ecr get-login-password --region "$AWS_REGION")
for i in 1 2; do : "${ECR_TOKEN:?}" && printf '{"auths":{"%s":{"auth":"%s"}}}' "$REGISTRY" "$(printf 'AWS:%s' "$ECR_TOKEN" | base64 | tr -d '\n')" | kubectl -n "$NAMESPACE" create secret generic gpu-debug-push --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson=/dev/stdin --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -; done
unset ECR_TOKEN
kubectl -n "$NAMESPACE" get secret gpu-debug-push -o jsonpath='{.data.\.dockerconfigjson}' | base64 -d | python3 -c 'import json,sys; d=json.load(sys.stdin); print("registries:", len(d["auths"]), "auth field present:", all("auth" in v for v in d["auths"].values()))'
kubectl -n "$NAMESPACE" delete job gpu-debug-build --ignore-not-found
kubectl delete namespace "$NAMESPACE"
