FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True \
    HOME=/opt/knowledge-vision

WORKDIR /app
RUN python -m pip install --no-cache-dir \
      paddlepaddle==3.3.0 paddleocr==3.8.0 "paddlex[ocr]==3.8.0" \
      "fastapi>=0.115,<1.0" "uvicorn>=0.34,<1.0" "pillow>=13,<14" \
    && useradd --uid 10002 --create-home --home-dir /opt/knowledge-vision knowledge-vision
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY vision_service /app/vision_service
# 在镜像构建时下载权重，机房运行时不依赖公网。
RUN python -c "from vision_service.server import _model; _model()" \
    && chown -R 10002:10002 /opt/knowledge-vision

USER 10002
EXPOSE 8000
CMD ["uvicorn", "vision_service.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
