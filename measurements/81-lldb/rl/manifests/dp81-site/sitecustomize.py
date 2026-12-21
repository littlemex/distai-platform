# [dp81] SGLang (srt/entrypoints/engine.py _set_envs_and_config) overwrites CUDA_MODULE_LOADING
# with AUTO before spawning its scheduler, which hides the GPU from a late debugger attach.
# Every new interpreter runs this first, before any cuInit, and restores EAGER when asked to.
import os
if os.environ.get("DP81_FORCE_EAGER") == "1":
    os.environ["CUDA_MODULE_LOADING"] = "EAGER"
    os.environ["CUDA_DISABLE_FUNCTION_LAZY_FINALIZATION"] = "1"
