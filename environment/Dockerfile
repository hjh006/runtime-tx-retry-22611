FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY starter/engine.py /app/engine.py
COPY starter/sample.json /app/sample.json
COPY starter/test_base.py /app/test_base.py
COPY starter/README.md /app/README.md
COPY starter/SEED.txt /app/SEED.txt

RUN python3 -m unittest /app/test_base.py -v
