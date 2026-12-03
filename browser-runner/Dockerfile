FROM mcr.microsoft.com/playwright/python:v1.60.0-noble

ENV VIRTUAL_ENV=/opt/browser-runner-venv
ENV PATH="/opt/browser-runner-venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BROWSER_BIND_HOST=0.0.0.0

WORKDIR /app
COPY requirements.txt .
RUN python -m venv "$VIRTUAL_ENV" \
    && pip install --no-cache-dir -r requirements.txt

COPY --chown=pwuser:pwuser server.py sessions.py egress.py read_schedule.js .
USER pwuser
CMD ["python", "server.py"]
