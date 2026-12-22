FROM node:22.20.0-bookworm-slim AS grader
FROM python:3.12.16-slim

# Reuse the exact Web scoring algorithm for old answers, with no external model calls.
COPY --from=grader /usr/local/bin/node /usr/local/bin/node
WORKDIR /app/src

COPY requirements.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY src/ ./
RUN echo '[]' | node insights/history_grader.cjs

RUN mkdir -p /app/uploads && chmod 777 /app/uploads

EXPOSE 4001

CMD ["gunicorn", "--workers", "3", "--bind", "0.0.0.0:4001", "app:app"]