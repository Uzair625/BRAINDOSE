FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --upgrade pip && pip install --no-cache-dir -r requirements.txt
COPY . .
ENV BRAINDOSE_DATA=/data/projects
EXPOSE 8765
CMD ["python", "app.py", "--no-browser", "--port", "8765"]
