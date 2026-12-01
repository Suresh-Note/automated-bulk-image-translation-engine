FROM python:3.12-slim-bookworm
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
ENV TRANSLATION_BROWSER=chromium TRANSLATION_HEADLESS=true
RUN pip install --no-cache-dir -r requirements.txt && python -m playwright install --with-deps --only-shell chromium
COPY backend ./backend
CMD ["sh", "-c", "exec python -m uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
