# CarolSync sidecar: torch + htdemucs, weights baked in (no runtime download).
FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/dadcoachengineer/carolsync" \
      org.opencontainers.image.licenses="MIT"

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Default CUDA 12.6 wheels (NVIDIA driver >= 560). CPU-only: --build-arg TORCH_INDEX=https://download.pytorch.org/whl/cpu
ARG TORCH_VERSION=2.14.1
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu126
RUN pip install --no-cache-dir torch==${TORCH_VERSION} --index-url ${TORCH_INDEX}

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

ENV HF_HOME=/models TORCH_HOME=/models
RUN python -c "from demucs.pretrained import get_model; get_model('htdemucs')"

COPY *.py ./
COPY ui ./ui
RUN chmod -R a+rX /models
ENV HF_HUB_OFFLINE=1
ENV CONFIG=/config/config.yaml
RUN useradd -r -u 10001 carolsync
USER carolsync
CMD ["python", "-u", "sidecar.py"]
