FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MARINE_DB_PATH=/data/marine.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts

RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8000

# 容器启动时确保表结构存在，再拉起 uvicorn
CMD ["sh", "-c", "python -c \"from app.database import init_db; init_db()\" && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
