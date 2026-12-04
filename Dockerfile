FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home lab && mkdir /ledger && chown lab /ledger
COPY . .
USER lab
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000", "--noreload"]
