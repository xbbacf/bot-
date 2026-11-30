FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt requirements-server.txt ./
RUN pip install -r requirements.txt -r requirements-server.txt

COPY . .

# 只监听容器内网，公网入口由 Caddy / nginx 承担
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "deploy.asgi:app", \
     "--host", "0.0.0.0", "--port", "8080", "--workers", "2"]
