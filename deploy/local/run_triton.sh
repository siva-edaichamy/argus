#!/usr/bin/env bash
# Dev stand-in for the A100 inference appliance: Triton on this workstation's GPU, inside WSL Ubuntu.
#   wsl -d Ubuntu -- bash /mnt/c/Users/sivae/OneDrive/Documents/GitHub/argus/deploy/local/run_triton.sh
# Builds the model repository from repo configs + locally exported weights, then (re)starts Triton.
# Ports are bound to 127.0.0.1 only (Windows reaches them through WSL localhost forwarding).
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin   # avoid Windows credential helpers
export DOCKER_CONFIG=${DOCKER_CONFIG:-$HOME/.docker-ag}

IMAGE=${TRITON_IMAGE:-nvcr.io/nvidia/tritonserver:26.09-py3}
REPO_DIR=$(cd "$(dirname "$0")/../.." && pwd)
WIN_USER=$(echo "$REPO_DIR" | sed -n 's#^/mnt/c/Users/\([^/]*\)/.*#\1#p')
WEIGHTS=${AG_MODELS_DIR:-/mnt/c/Users/$WIN_USER/AppData/Local/argus/models}
MODELS=$HOME/ag-models

for m in "$REPO_DIR"/inference/triton/*/; do
  name=$(basename "$m")
  mkdir -p "$MODELS/$name/1" "$MODELS/$name/trt_cache"
  cp "$m/config.pbtxt" "$MODELS/$name/config.pbtxt"
  src="$WEIGHTS/$name/model.onnx"
  if [ -f "$src" ] && ! cmp -s "$src" "$MODELS/$name/1/model.onnx"; then
    (cd "$WEIGHTS/$name" && sha256sum -c model.onnx.sha256)
    cp "$src" "$MODELS/$name/1/model.onnx"
  fi
done

# --exit-on-error=false: a model that fails to load (say, a bad re-ID config) must not take detection down.
docker rm -f ag-triton >/dev/null 2>&1 || true
docker run -d --name ag-triton --gpus all --restart unless-stopped \
  -p 127.0.0.1:8000:8000 -p 127.0.0.1:8001:8001 -p 127.0.0.1:8002:8002 \
  -v "$MODELS":/models "$IMAGE" \
  tritonserver --model-repository=/models --log-verbose=0 --exit-on-error=false
echo "ag-triton starting; first load builds TensorRT engines (minutes). Watch: docker logs -f ag-triton"
