FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY auditor ./auditor

# Do not run as root inside the container.
RUN useradd --uid 10001 --create-home appuser
USER 10001

ENTRYPOINT ["python", "-m", "auditor"]
