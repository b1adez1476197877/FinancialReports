FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home monitor \
    && mkdir /data && chown monitor:monitor /data
COPY config.yaml .
COPY payments_monitor ./payments_monitor
USER monitor
CMD ["python", "-m", "uvicorn", "payments_monitor.api:app", "--host", "0.0.0.0", "--port", "8000"]
