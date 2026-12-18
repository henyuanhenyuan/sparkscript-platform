FROM python:3.12-slim

WORKDIR /workspace/services/api

COPY services/api/pyproject.toml ./
COPY services/api/app ./app
RUN pip install --no-cache-dir .

COPY services/api/alembic.ini ./
COPY services/api/alembic ./alembic
COPY data ./data

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
