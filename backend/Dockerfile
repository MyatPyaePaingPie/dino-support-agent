# Build context is the REPO ROOT (not backend/) so the image can include
# data/seed_policies. Railway: set the service's Dockerfile path to
# backend/Dockerfile with the root as build context.
FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY data ./data
ENV SEED_DIR=/app/data/seed_policies
EXPOSE 8000
# Railway injects PORT; default to 8000 for local runs.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
