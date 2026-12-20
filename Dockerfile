FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SECURE_BLOCKCHAIN_DATA=/data
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY run_demo.py .
COPY secure_blockchain/ secure_blockchain/

# The program runs without root rights and can only write to these folders.
RUN useradd --system --no-create-home ledger \
    && mkdir /data /public /secret \
    && chown ledger /data /public /secret
USER ledger

EXPOSE 8100
HEALTHCHECK --interval=10s --timeout=5s --start-period=40s CMD \
    ["python", "-c", "import os, urllib.request as r; r.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT', 8100)}/health\", timeout=4)"]

# By default one container runs everything. docker-compose.yml splits it up.
CMD ["python", "run_demo.py", "--no-browser", "--host", "0.0.0.0"]
