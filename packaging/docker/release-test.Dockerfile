FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg mkvtoolnix tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . .
RUN python -m pip install --upgrade pip \
    && python -m pip install ".[gui,ocr,test]"

CMD ["sh", "-lc", "python -m pytest -q -o cache_dir=/tmp/pytest-cache && nyx-translator --check"]
