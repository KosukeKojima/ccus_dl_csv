FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PYTHONUTF8=1 \
    TZ=Asia/Tokyo

WORKDIR /app

# xvfb permits the existing headless=false Playwright code to run without a GUI.
RUN apt-get update && apt-get install -y --no-install-recommends xvfb xauth fonts-noto-cjk libatomic1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements_mysql.txt /app/requirements_mysql.txt
RUN pip install --no-cache-dir -r requirements_mysql.txt \
    && python -m playwright install --with-deps chromium

COPY main.py monthly_dl.py calender_dl.py box_folder.py box_upload.py mysql_history.py /app/
RUN mkdir -p /app/logs /app/screenshots /app/downloads
EXPOSE 8000
CMD ["xvfb-run", "-a", "python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
