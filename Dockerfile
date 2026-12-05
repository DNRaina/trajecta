FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/workspace

RUN useradd --create-home --shell /bin/bash trajecta
WORKDIR /workspace
RUN chown trajecta:trajecta /workspace

USER trajecta

CMD ["python", "-c", "import time; [time.sleep(3600) for _ in iter(int, 1)]"]
