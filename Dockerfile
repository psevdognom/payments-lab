FROM node:22-alpine AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home lab && mkdir /ledger && chown lab /ledger
COPY . .
COPY --from=frontend /build/dist/ ./frontend/dist/
USER lab
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000", "--noreload"]
