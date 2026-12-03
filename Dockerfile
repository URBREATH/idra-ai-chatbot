FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
	PYTHONUNBUFFERED=1 \
	PIP_NO_CACHE_DIR=1 \
	UVICORN_WORKERS=1 \
	HF_HOME=/tmp/huggingface \
	TRANSFORMERS_CACHE=/tmp/huggingface \
	XDG_CACHE_HOME=/tmp/.cache

WORKDIR /app

RUN apt-get update \
	&& apt-get install -y --no-install-recommends gcc \
	&& rm -rf /var/lib/apt/lists/* \
	&& groupadd --gid 10001 app \
	&& useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 -r /app/requirements.txt

COPY --chown=app:app . /app

USER app

EXPOSE 3000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port 3000 --workers ${UVICORN_WORKERS:-1}"]
