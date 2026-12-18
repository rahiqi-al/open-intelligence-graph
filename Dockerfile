# Streamlit app image (the "app" service). Airflow has its own image in airflow/Dockerfile.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    HF_HOME=/app/.hf_cache \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_VERBOSITY=error \
    TRANSFORMERS_VERBOSITY=error

WORKDIR /app

# CPU-only torch first, otherwise sentence-transformers pulls the much larger CUDA build
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu

# requirements first so code changes don't reinstall packages
COPY requirements*.txt ./
RUN pip install -r requirements.txt -r requirements-ml.txt -r requirements-llm.txt \
                -r requirements-app.txt -r requirements-eval.txt

COPY src ./src
COPY app ./app
COPY scripts ./scripts
COPY config ./config
COPY .streamlit ./.streamlit

EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health')"
CMD ["streamlit", "run", "app/streamlit_app.py", "--server.port=8501", "--server.address=0.0.0.0"]