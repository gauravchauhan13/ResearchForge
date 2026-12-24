FROM python:3.12-slim-bookworm
ENV PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt && pip check
COPY apps/api /app/apps/api
COPY apps/research_mcp /app/apps/research_mcp
RUN useradd --create-home --uid 10001 forge && install -d -m 700 -o forge -g forge /data
WORKDIR /data
USER forge
CMD ["python", "-m", "uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
