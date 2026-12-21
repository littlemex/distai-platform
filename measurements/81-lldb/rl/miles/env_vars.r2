# R2: two nodes, disaggregated, Qwen3-1.7B. Trainer pod on node-b (4 GPU, TP2 x DP2),
# rollout pod on node-a (6 engines x TP1; A1 holds the other 2 GPUs there).
# Weight sync (NCCL broadcast trainer rank0 -> 6 engines) is the only traffic crossing nodes.
# NET selects the transport: RUN_NET=socket|efa.
export PROMPT_DATA="/fsx/data/dapo-math-17k/dapo-math-17k.jsonl"
export EVAL_DATA="/fsx/data/aime-2024/aime-2024.jsonl"
export LEARNING_RATE="1e-6" ROLLOUT_TEMPERATURE=1.0 RM_TYPE="deepscaler"
export MODEL_NAME="Qwen/Qwen3-1.7B"
export MODEL_LOCAL="/fsx/models/Qwen3-1.7B"
export MODEL_DIST="/fsx/models/Qwen3-1.7B_torch_dist"
export MODEL_SCRIPT="qwen3-1.7B.sh"
export COLOCATE="false"
export TP_SIZE=2 PP_SIZE=1 CP_SIZE=1 EP_SIZE=1
export ACTOR_NUM_NODES=1 ACTOR_GPUS_PER_NODE=4
export ROLLOUT_NUM_GPUS=6 ROLLOUT_GPUS_PER_ENGINE=1
export GPUS_PER_WORKER=6
export MAX_TOKENS_PER_GPU=8192
export ROLLOUT_MAX_RESPONSE_LEN=1024
export NAMESPACE="lldb-exp" FSX_CLAIM="unused" RAY_CLUSTER_NAME="a2-miles"
export EFA_PER_NODE=2
export CHECKPOINT_DIR="/fsx/runs/r2-${RUN_NET:-efa}${RUN_TAG:-}/ckpt"
export SAVE_INTERVAL=1000
export NUM_ROLLOUT="${NUM_ROLLOUT_OVERRIDE:-10}"
export ROLLOUT_BATCH_SIZE=8 N_SAMPLES_PER_PROMPT=8 GLOBAL_BATCH_SIZE=64 NUM_STEPS_PER_ROLLOUT=1
export SGLANG_MEM_FRACTION=0.7
export TENSORBOARD_DIR="/fsx/tb/r2-${RUN_NET:-efa}${RUN_TAG:-}"
# [dp81 diff] sm_120: TE FusedAttention gives NaN log-probs inside Megatron (04), so unfused.
# [dp81 diff] the awsome recipe leaves Megatron's default dropout 0.1 on (upstream run-qwen3-4B.sh sets 0.0).
export SM120_ARGS="--attention-backend unfused --attention-dropout 0.0 --hidden-dropout 0.0 --attention-softmax-in-fp32 --accumulate-allreduce-grads-in-fp32"
export EXTRA_TRAIN_ARGS="--skip-eval-before-train --eval-interval 1000 ${SM120_ARGS} ${BISECT_ARGS:-}"
. "$(dirname "${BASH_SOURCE[0]:-$0}")/scripts/derive_topology.sh"
# [dp81 diff] worker Pods differ in GPU count (4 + 6); derive_topology assumes equal workers.
export WORKER_REPLICAS=2 CLUSTER_GPUS=10
export RUN_NCCL_DEBUG=INFO
case "${RUN_NET:-efa}" in
  socket) export RUN_EXTRA_ENV="NCCL_DEBUG_SUBSYS=INIT,NET NCCL_NET=Socket ${RUN_EXTRA_ENV_ADD:-}" ;;
  efa)    export RUN_EXTRA_ENV="NCCL_DEBUG_SUBSYS=INIT,NET FI_PROVIDER=efa ${RUN_EXTRA_ENV_ADD:-}" ;;
esac
