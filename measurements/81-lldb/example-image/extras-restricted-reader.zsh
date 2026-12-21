export PATH=${KUBECTL_DIR}:$PATH KUBECONFIG=${KUBECONFIG} AWS_PROFILE=default
cd ${REPO_CLONE}
source ${FIRST_BLOCK}
export NAMESPACE=gpu-debug-extra
setopt verbose
render manifests/00-namespace.yaml | kubectl apply -f -
kubectl label namespace "$NAMESPACE" pod-security.kubernetes.io/enforce=restricted --overwrite
render manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
render manifests/target-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
render manifests/core-reader-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core pod/gpu-debug-target pod/gpu-debug-core-reader --timeout=15m
kubectl -n "$NAMESPACE" exec gpu-debug-core -- id
unsetopt verbose; echo '[README interactive line, exception session, run by expect]'; expect $(dirname "$0")/interactive.exp "$NAMESPACE" exception; setopt verbose
kubectl -n "$NAMESPACE" exec gpu-debug-core -- illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- lldb -b -o "target create --core /cores/illegal-address.nvcudmp" -o "thread list" -o "register read PC errorPC" -o "thread select 78" -o "frame variable i q"
kubectl -n "$NAMESPACE" cp gpu-debug-core:/cores/illegal-address.nvcudmp "$CORE_DIR/illegal-address.nvcudmp"
kubectl get node "$(kubectl -n "$NAMESPACE" get pod gpu-debug-core-reader -o jsonpath='{.spec.nodeName}')" -o jsonpath='{.metadata.labels.node\.kubernetes\.io/instance-type} nvidia.com/gpu={.status.allocatable.nvidia\.com/gpu}{"\n"}'
kubectl -n "$NAMESPACE" exec gpu-debug-core-reader -- bash -c 'id; ls /dev/nvidia* 2>&1 | head -n 1; ldconfig -p | grep -c -E "libcuda|libcudadebugger" || true'
kubectl -n "$NAMESPACE" cp "$CORE_DIR/illegal-address.nvcudmp" gpu-debug-core-reader:/cores/illegal-address.nvcudmp
kubectl -n "$NAMESPACE" exec gpu-debug-core-reader -- lldb -b -o "target create --core /cores/illegal-address.nvcudmp" -o "thread list" -o "frame variable" -o "register read PC errorPC" -o "thread select 78" -o "frame variable i q"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- env CUDA_ENABLE_CPU_COREDUMP_ON_EXCEPTION=0 CUDA_COREDUMP_FILE=/cores/cpu0.nvcudmp illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- env -u CUDA_ENABLE_COREDUMP_ON_EXCEPTION -u CUDA_COREDUMP_FILE illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- env CUDA_COREDUMP_FILE=/cores/core.%h.%p.nvcudmp illegal-address-debug; echo "exit=$?"
kubectl -n "$NAMESPACE" exec gpu-debug-core -- ls -l /cores
kubectl -n "$NAMESPACE" exec gpu-debug-core -- bash -c 'cat /proc/sys/kernel/core_pattern; ulimit -c 0; ulimit -c; illegal-address-debug; echo "exit=$?"'
kubectl -n "$NAMESPACE" exec gpu-debug-core -- bash -c 'lldb -b -o "run" illegal-address-debug 2>&1 | tail -n 3'
kubectl -n "$NAMESPACE" exec gpu-debug-target -c app -- bash -c 'echo "NVIDIA_VISIBLE_DEVICES=${NVIDIA_VISIBLE_DEVICES:0:4}..."; ls /dev/nvidia* | head -n 3'
export DEBUG_CONTAINER=lldb-$(date +%s)
kubectl -n "$NAMESPACE" debug gpu-debug-target --target=app --profile=restricted --image="$IMAGE" --container="$DEBUG_CONTAINER" --attach=false -- sleep 3600
for i in {1..60}; do kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath="{.status.ephemeralContainerStatuses[?(@.name==\"$DEBUG_CONTAINER\")].state.running.startedAt}" | grep -q . && break; sleep 5; done
kubectl -n "$NAMESPACE" get pod gpu-debug-target -o jsonpath="{.spec.ephemeralContainers[?(@.name==\"$DEBUG_CONTAINER\")].securityContext}{\"\n\"}"
kubectl -n "$NAMESPACE" exec gpu-debug-target -c "$DEBUG_CONTAINER" -- bash -c 'id; echo "NVIDIA_VISIBLE_DEVICES=${NVIDIA_VISIBLE_DEVICES:-unset}"; ls /dev/nvidia* 2>&1 | head -n 1; ldconfig -p | grep -c -E "libcuda|libcudadebugger" || true'
kubectl -n "$NAMESPACE" exec gpu-debug-target -c "$DEBUG_CONTAINER" -- bash -c 'pid=$(pgrep -x gpu-heartbeat); lldb -b -o "target create /proc/$pid/exe" -o "process attach -p $pid" -o "thread backtrace 1" -o "detach" 2>&1 | grep -E "frame #[0-9]+:" | head -n 4'
for i in 1 2 3 4 5; do kubectl -n "$NAMESPACE" exec gpu-debug-target -c "$DEBUG_CONTAINER" -- bash -c 'pid=$(pgrep -x gpu-heartbeat); lldb -b -o "script import time" -o "target create /proc/$pid/exe" -o "target modules search-paths add / /proc/$pid/root/" -o "script t0=time.monotonic()" -o "process attach -p $pid" -o "thread backtrace all" -o "detach" -o "script print(\"attach_to_detach_s=%.3f\" % (time.monotonic()-t0))"' 2>&1 | grep "^attach_to_detach_s="; sleep 5; done
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app | grep launches_per_s | sort -t= -k3 -n | head -n 7
kubectl -n "$NAMESPACE" logs gpu-debug-target -c app --tail=2
kubectl delete namespace "$NAMESPACE"
rm -rf "$CORE_DIR"
