FROM python:3.12-slim
# ADR-016: единая кодировка UTF-8. LANG/LC_ALL задают локаль контейнера,
# PYTHONUTF8 и PYTHONIOENCODING гарантируют UTF-8 для stdout/stderr и файлов
# независимо от локали хоста, из которого запущен docker compose.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8 LC_ALL=C.UTF-8 \
    PYTHONUTF8=1 PYTHONIOENCODING=utf-8
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . ./
CMD ["python", "run_import.py"]
