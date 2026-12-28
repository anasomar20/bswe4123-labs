# Build the dependency layer independently so source edits reuse pip's cached layer.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown app:app /app /data

# Explicit runtime/client/test files only; data, logs and local environments are not copied.
COPY --chown=app:app booking_service.py exam_scheduler.py messaging.py \
    notifier.py timetable_service.py exams.py exams.csv \
    seed_rooms.py probe_booking_replicas.py peek_dead.py ./

USER app:app
EXPOSE 8000 8001
CMD ["python", "-c", "print('Set the service command in compose.yaml')"]
