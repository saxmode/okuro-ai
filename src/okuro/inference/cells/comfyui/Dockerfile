# syntax=docker/dockerfile:1
# SPDX-License-Identifier: Apache-2.0
#
# okuro ComfyUI arch base (Architecture v2 §3a): ONE common stage, two targets.
#
#   okuro cell build comfyui --arch ada   ->  docker build --target ada -t okuro/comfyui-ada:<tag>
#   okuro cell build comfyui --arch bw    ->  docker build --target bw  -t okuro/comfyui-bw:<tag>
#
# Both targets share every layer of `common` (ComfyUI at a commit, torch cu130,
# its requirements, RUNTIME_EXTRAS, the shared packs at their commits); they
# differ only in the arch's kernel list and start flags. Defaults are the live
# install's lock (~/.okuro/comfyui-v038/okuro-install.json + constraints.txt,
# 2026-10-02): ComfyUI v0.38.2 daeb5e5, torch 2.14.1+cu130. The model layer
# (P1c) is a later `FROM okuro/comfyui-<arch>:<tag>` rendered from recorded
# cell steps — never a `docker commit`.
#
# Runtime contract shared with okuro.inference.cell:
#   uid/gid 65532 (`okuro`), HOME /tmp/home, read-only root in every container
#   /opt/okuro/layer            the model layer workdir (cells mount it RW)
#   PYTHONPATH                  /opt/okuro/layer/lib/python3.12/site-packages
#   PATH / LD_LIBRARY_PATH      + the layer's usr/bin and usr/lib (a cell's rootless apt try)
#   /etc/okuro/extra_model_paths.yaml   loads /opt/okuro/layer/custom_nodes
#   /opt/okuro/start-comfyui    the default command (listens on 0.0.0.0:8188)

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

FROM ${PYTHON_IMAGE} AS common
ARG COMFYUI_REPO=https://github.com/comfyanonymous/ComfyUI
ARG COMFYUI_COMMIT=daeb5e53681e2b10a3f0727d9ec5bc90784bee10
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu130
ARG TORCH_VERSION=2.14.1
ARG TORCHVISION_VERSION=0.29.1
ARG TORCHAUDIO_VERSION=2.11.0
ARG CELL_UID=65532

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/comfyui/venv \
    PATH=/opt/okuro/layer/bin:/opt/okuro/layer/usr/bin:/opt/comfyui/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONPATH=/opt/okuro/layer/lib/python3.12/site-packages \
    LD_LIBRARY_PATH=/opt/okuro/layer/usr/lib/x86_64-linux-gnu:/opt/okuro/layer/lib/x86_64-linux-gnu \
    HOME=/tmp/home

# git (packs), a compiler (custom-node deps that build), the GL/glib/ffmpeg
# libraries opencv and the video packs load at import.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates build-essential \
      libgl1 libglib2.0-0 ffmpeg \
 && rm -rf /var/lib/apt/lists/*

RUN groupadd -g "${CELL_UID}" okuro \
 && useradd -u "${CELL_UID}" -g "${CELL_UID}" -M -d /tmp/home -s /usr/sbin/nologin okuro

RUN git clone --filter=blob:none "${COMFYUI_REPO}" /opt/comfyui \
 && git -C /opt/comfyui checkout --detach "${COMFYUI_COMMIT}" \
 && test "$(git -C /opt/comfyui rev-parse HEAD)" = "${COMFYUI_COMMIT}"

# torch first, from the CUDA 13.0 index, then pinned as a constraint so no
# requirements file can swap it (comfy_install.write_constraints, same rule).
RUN python -m venv /opt/comfyui/venv \
 && pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir --index-url "${TORCH_INDEX}" \
      "torch==${TORCH_VERSION}" "torchvision==${TORCHVISION_VERSION}" "torchaudio==${TORCHAUDIO_VERSION}" \
 && pip list --format=freeze | grep -iE '^(torch|torchvision|torchaudio)==' > /opt/comfyui/constraints.txt \
 && pip install --no-cache-dir -r /opt/comfyui/requirements.txt -c /opt/comfyui/constraints.txt \
 && pip install --no-cache-dir -c /opt/comfyui/constraints.txt requests

# The shared packs (every live layer uses them), each at its commit.
COPY packs.lock /opt/okuro/packs.lock
RUN set -eu; grep -vE '^\s*(#|$)' /opt/okuro/packs.lock | while read -r name repo commit; do \
      git clone --filter=blob:none "$repo" "/opt/comfyui/custom_nodes/$name"; \
      git -C "/opt/comfyui/custom_nodes/$name" checkout --detach "$commit"; \
      test "$(git -C "/opt/comfyui/custom_nodes/$name" rev-parse HEAD)" = "$commit"; \
      if [ -f "/opt/comfyui/custom_nodes/$name/requirements.txt" ]; then \
        pip install --no-cache-dir -r "/opt/comfyui/custom_nodes/$name/requirements.txt" \
          -c /opt/comfyui/constraints.txt; \
      fi; \
    done

COPY extra_model_paths.yaml /etc/okuro/extra_model_paths.yaml
COPY start-comfyui /opt/okuro/start-comfyui
RUN chmod 0755 /opt/okuro/start-comfyui \
 && mkdir -p /opt/okuro/layer/custom_nodes /opt/okuro/layer/lib/python3.12/site-packages /opt/okuro/layer/bin \
 && python -c "import torch, sys; print('torch', torch.__version__, 'cuda', torch.version.cuda)"

LABEL org.opencontainers.image.title="okuro ComfyUI base" \
      okuro.cell.base="comfyui" \
      okuro.comfyui.commit="${COMFYUI_COMMIT}" \
      okuro.torch="${TORCH_VERSION}"

USER ${CELL_UID}:${CELL_UID}
WORKDIR /opt/comfyui
EXPOSE 8188
CMD ["/opt/okuro/start-comfyui"]

# ---- Ada Lovelace (sm_89), e.g. RTX 6000 Ada ---------------------------------------
FROM common AS ada
ENV OKURO_ARCH=ada \
    TORCH_CUDA_ARCH_LIST="8.9" \
    COMFY_ARGS="--cache-ram 32 --disable-dynamic-vram"
LABEL okuro.arch="ada"

# ---- Blackwell (sm_120), e.g. RTX PRO 4000 Blackwell -------------------------------
FROM common AS bw
ENV OKURO_ARCH=bw \
    TORCH_CUDA_ARCH_LIST="12.0" \
    COMFY_ARGS="--disable-dynamic-vram"
LABEL okuro.arch="bw"
