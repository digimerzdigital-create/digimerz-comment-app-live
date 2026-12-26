FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY templates templates
ENV HOST=0.0.0.0 PORT=8000 DATA_DIR=/data BEHIND_PROXY=true PYTHONUNBUFFERED=1
CMD ["python", "app.py"]
