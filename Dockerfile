FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1

# 安装 FFmpeg（音视频处理/截帧）与 curl（健康检查）
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 引入 uv（官方推荐方式）
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# 1. 先安装锁定依赖（不含项目源码，充分利用 Docker 缓存）
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# 2. 再拷贝业务源码与前端静态页
COPY main.py ./
COPY app ./app
COPY frontend ./frontend

# 确保运行时数据目录存在
RUN mkdir -p /app/work/tasks /app/work/subs /app/work/screenshots /app/work/indexes

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8483

# 必须绑定 0.0.0.0 供 Nginx 容器访问；保持单进程确保进程内线程池与锁一致
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8483"]