FROM python:3.13-slim
# Optional packages: LibreOffice for old .doc files (large), and languages for OCR_LANGUAGES. For example:
# docker build --build-arg EXTRA="libreoffice-writer-nogui tesseract-ocr-hin tesseract-ocr-chi-sim"
ARG EXTRA=""
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr $EXTRA && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY web web
RUN useradd --create-home rag && mkdir /data && chown rag /data
USER rag
ENV DATA_DIR=/data PORT=8000
VOLUME /data
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn --factory app.api.main:create_app --host 0.0.0.0 --port $PORT"]
