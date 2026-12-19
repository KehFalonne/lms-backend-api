#!/bin/sh
set -e

echo "Storage provider: ${STORAGE_PROVIDER:-LOCAL} bucket: ${AWS_STORAGE_BUCKET_NAME:-<none>} region: ${AWS_S3_REGION_NAME:-<none>}"

echo "Starting database migrations..."
python manage.py migrate --noinput

echo "Starting Daphne on port ${PORT:-8000}..."
exec daphne -b 0.0.0.0 -p "${PORT:-8000}" config.asgi:application
