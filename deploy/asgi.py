"""uvicorn / gunicorn 入口：

    python -m uvicorn deploy.asgi:app --host 0.0.0.0 --port 8080 --workers 2

模块级构造 App() 会读取 .env / 环境变量，容器与 systemd 里必须先注入凭证。
"""
from main import create_app

app = create_app()
