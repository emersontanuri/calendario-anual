FROM python:3.12-slim

WORKDIR /app

COPY app.py ./
COPY static ./static

RUN useradd --system --no-create-home app \
    && mkdir -p /data \
    && chown -R app:app /app /data

USER app

ENV HOST=0.0.0.0 \
    PORT=8080 \
    DB_PATH=/data/calendario.db

EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/health', timeout=3)"

CMD ["python", "app.py"]
