FROM python:3.12-slim

WORKDIR /app

COPY qr_attendance/requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY qr_attendance/app.py .
COPY qr_attendance/templates ./templates
COPY qr_attendance/static ./static

RUN mkdir -p /data

ENV ATTENDANCE_DB=/data/attendance.db

EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]