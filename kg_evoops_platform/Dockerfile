FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV KG_EVOOPS_DB=/app/data/kg_evoops.sqlite3
ENV KG_EVOOPS_HOST=0.0.0.0
ENV KG_EVOOPS_PORT=8000

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["python", "run_dev.py"]
