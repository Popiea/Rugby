# Imagine pentru Hugging Face Spaces (Docker) sau orice server cu Docker.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-inter fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
RUN useradd -m -u 1000 studio
WORKDIR /home/studio/app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=studio . .
USER studio
ENV PORT=7860 STUDIO_DATA=/home/studio/data PYTHONUNBUFFERED=1
EXPOSE 7860
CMD ["./run.sh"]
