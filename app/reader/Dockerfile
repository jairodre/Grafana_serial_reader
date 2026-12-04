FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --requirement requirements.txt
COPY serial_reader.py reader_manager.py pm1xx.py ./
CMD ["python", "/app/serial_reader.py", "--help"]
