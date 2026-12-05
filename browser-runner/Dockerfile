FROM mcr.microsoft.com/playwright/python:v1.60.0-noble

ENV PYTHONPATH=/opt/browser-runner-deps \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ANONYMIZED_TELEMETRY=false \
    BROWSER_USE_AUTO_LOGIN=false \
    BROWSER_BIND_HOST=0.0.0.0

WORKDIR /app
COPY requirements.txt .
# 基础镜像自带 pip，但没有 ensurepip；用独立目录保留应用的依赖版本。
RUN python -m pip install --no-cache-dir --target "$PYTHONPATH" -r requirements.txt

COPY --chown=pwuser:pwuser server.py sessions.py egress.py browser_use_worker.py ./
COPY --chown=pwuser:pwuser read_schedule.js read_overview.js inspect_form_field.js page_step.js ./
USER pwuser
CMD ["python", "server.py"]
