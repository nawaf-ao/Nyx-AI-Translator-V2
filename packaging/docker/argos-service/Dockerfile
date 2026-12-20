FROM python:3.11-slim@sha256:baf89808ec37adeaab83cec287adb4a2afa4a11c1d51e961c7ec737877e61af6

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN python -m pip install --no-cache-dir numpy==1.26.4 && \
    python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.2.2 && \
    python -m pip install --no-cache-dir argostranslate==1.9.6

WORKDIR /app
COPY server.py /app/server.py

EXPOSE 5001
CMD ["python", "/app/server.py"]
