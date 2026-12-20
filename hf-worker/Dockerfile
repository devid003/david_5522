# Devinity video worker for a free Hugging Face Space (Docker, CPU basic).
# It takes video jobs from the website; when it's asleep or busy, GitHub makes them instead.
FROM python:3.12-slim-bookworm
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends ffmpeg fonts-dejavu-core git curl ca-certificates unzip gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y -qq nodejs \
    && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh \
    && git clone -q --depth 1 https://github.com/devid003/david_5522 /tmp/repo \
    && pip install --no-cache-dir -r /tmp/repo/clipper/requirements.txt \
    && pip install --no-cache-dir -U --pre "yt-dlp[default]" kokoro-onnx soundfile \
    && npx -y playwright install-deps chromium \
    && rm -rf /var/lib/apt/lists/* /tmp/repo
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PORT=7860 UPLOAD_RESULTS=1 WORKERS=1 WORK_DIR=/home/user/work LOCAL_CLIPS_DIR=/home/user/clips
WORKDIR /home/user
EXPOSE 7860
# Always runs the newest code from GitHub (a restart of the Space updates it).
CMD sh -c 'rm -rf app && git clone -q --depth 1 https://github.com/devid003/david_5522 app && exec python app/clipper/vps_runner.py'
