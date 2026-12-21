export PATH=${KUBECTL_DIR}:$PATH KUBECONFIG=${KUBECONFIG} AWS_PROFILE=default
cd ${REPO_CLONE}/examples/tools/gpu-debug
export AWS_REGION=eu-south-2
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
: "${AWS_ACCOUNT_ID:?}"
export NAMESPACE=gpu-debug-cpreset GPU_NODEPOOL=g7s ECR_REPOSITORY=${ECR_REPOSITORY:?} IMAGE_TAG=lldb-ebc66f26-cuda13.2
export REGISTRY=${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com
IMAGE_DIGEST=$(aws ecr describe-images --region "$AWS_REGION" --repository-name "$ECR_REPOSITORY" --image-ids imageTag="$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
: "${IMAGE_DIGEST:?}"
export IMAGE_REF=${REGISTRY}/${ECR_REPOSITORY}@${IMAGE_DIGEST}
setopt verbose
echo "$IMAGE_DIGEST"
sed -e "s|__NAMESPACE__|${NAMESPACE}|g" manifests/00-namespace.yaml | kubectl apply -f -
sed -e "s|__IMAGE__|${IMAGE_REF}|g" -e "s|__GPU_NODEPOOL__|${GPU_NODEPOOL}|g" manifests/core-gpu-pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" wait --for=condition=Ready pod/gpu-debug-core --timeout=15m
kubectl -n "$NAMESPACE" exec gpu-debug-core -- illegal-address-debug
kubectl -n "$NAMESPACE" exec gpu-debug-core -- stat -c %s /cores/illegal-address.nvcudmp
T=$(mktemp -d)
for i in {1..10}; do kubectl -n "$NAMESPACE" cp gpu-debug-core:/cores/illegal-address.nvcudmp "$T/copy-$i" >/dev/null 2>"$T/err-$i"; echo "copy $i: exit=$? bytes=$(wc -c < "$T/copy-$i" | tr -d ' ') $(grep -o 'connection reset by peer' "$T/err-$i" | head -n 1)"; done
short=$(for i in {1..10}; do [ "$(wc -c < "$T/copy-$i" | tr -d ' ')" -lt 11813868 ] && echo "$T/copy-$i"; done | head -n 1)
echo "shorter copy: ${short:+yes}"
[ -n "$short" ] && kubectl -n "$NAMESPACE" cp "$short" gpu-debug-core:/cores/short.nvcudmp && kubectl -n "$NAMESPACE" exec gpu-debug-core -- bash -c 'stat -c %s /cores/short.nvcudmp; lldb -b -o "target create --core /cores/short.nvcudmp" -o "thread list" 2>&1 | head -n 6'
rm -rf "$T"
kubectl delete namespace "$NAMESPACE"
