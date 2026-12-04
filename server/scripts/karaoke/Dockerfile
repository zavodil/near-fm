# Karaoke worker: Demucs (vocal separation) + stable-ts (Whisper lyric alignment), CPU only.
# Build: docker build -t near-fm-karaoke server/scripts/karaoke
# Models are baked in, so runs need no network except the song download.
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# CPU wheels (no CUDA, ~10x smaller). torchaudio < 2.9: Demucs saves stems with torchaudio.save.
RUN pip install --no-cache-dir torch==2.5.1 torchaudio==2.5.1 \
      --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir demucs==4.0.1 "stable-ts>=2.17,<3"

ENV TORCH_HOME=/models/torch \
    WHISPER_DIR=/models/whisper \
    DEMUCS_MODEL=htdemucs \
    WHISPER_MODEL=base \
    NUMBA_CACHE_DIR=/tmp \
    HOME=/tmp \
    PYTHONUNBUFFERED=1

RUN python -c "from demucs.pretrained import get_model; get_model('htdemucs')" \
    && python -c "import stable_whisper; stable_whisper.load_model('base', download_root='/models/whisper')" \
    && chmod -R a+rX /models

WORKDIR /app
COPY lyrics.py karaoke.py worker.py test_lyrics.py ./
ENTRYPOINT ["python", "/app/karaoke.py"]
