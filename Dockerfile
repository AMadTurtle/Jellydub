# Jellyfin with the JellyDub worker's Python environment baked in.
#   docker build -t jellyfin-jellydub .
# Then use this image instead of jellyfin/jellyfin in your compose file.
# For a GPU, run with the NVIDIA container toolkit (--gpus all / deploy.resources.devices).
ARG JELLYFIN_VERSION=12.4
FROM jellyfin/jellyfin:${JELLYFIN_VERSION}

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv espeak-ng ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Use uv to get a pinned Python 3.12 (some TTS packages lag behind the newest Python).
COPY worker-requirements.txt /opt/jellydub/requirements.txt
RUN python3 -m venv /opt/uv \
 && /opt/uv/bin/pip install --no-cache-dir uv \
 && UV_PYTHON_INSTALL_DIR=/opt/jellydub/python /opt/uv/bin/uv venv --python 3.12 /opt/jellydub/venv \
 && /opt/uv/bin/uv pip install --no-cache --python /opt/jellydub/venv/bin/python -r /opt/jellydub/requirements.txt \
 && /opt/uv/bin/uv pip install --no-cache --python /opt/jellydub/venv/bin/python nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*" \
 && ln -s "$(/opt/jellydub/venv/bin/python -c 'import site; print(site.getsitepackages()[0])')" /opt/jellydub/site

# Let ctranslate2 (faster-whisper) find the CUDA libraries installed by pip.
ENV LD_LIBRARY_PATH=/opt/jellydub/site/nvidia/cublas/lib:/opt/jellydub/site/nvidia/cudnn/lib
# Keep downloaded Whisper/Kokoro models in /config so they survive container rebuilds.
ENV HF_HOME=/config/jellydub-models
