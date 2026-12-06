FROM python:3.12-slim-bookworm

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY ocr_tool/requirements.txt ./ocr_tool/
RUN pip install --no-cache-dir -r ocr_tool/requirements.txt

COPY QuickCode.html ./
COPY ocr_tool/*.py ./ocr_tool/
COPY ocr_tool/templates/*.html ./ocr_tool/templates/
COPY ocr_tool/tessdata/*.traineddata ./ocr_tool/tessdata/

CMD ["python", "-u", "ocr_tool/scan_server.py"]
