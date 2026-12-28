FROM node:22-bookworm-slim AS frontend
WORKDIR /frontend
COPY frontend/package.json ./
RUN npm install --legacy-peer-deps --no-audit --no-fund
COPY frontend/ ./
ENV REACT_APP_BACKEND_URL=
ENV CI=true
RUN DISABLE_ESLINT_PLUGIN=true npm run build

FROM python:3.11-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FRONTEND_BUILD=/app/frontend/build \
    PLAYWRIGHT_BROWSERS_PATH=/app/tools/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libatomic1 libstdc++6 \
 && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt \
 && python -m playwright install chromium
COPY backend /app/backend
COPY --from=frontend /frontend/build /app/frontend/build
WORKDIR /app/backend
EXPOSE 8000
CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000}"]
