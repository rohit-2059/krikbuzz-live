FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8000 DATABASE_PATH=/app/data/krikbuzz.sqlite3
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home krikbuzz \
    && mkdir -p /app/data \
    && chown krikbuzz:krikbuzz /app/data
COPY server ./server
COPY public ./public
USER krikbuzz
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ['PORT'] + '/api/health', timeout=2).close()"
CMD ["python", "-m", "server"]
