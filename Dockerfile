FROM node:22.23.5-alpine AS web-build

WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web/index.html apps/web/vite.config.js ./
COPY apps/web/src ./src
COPY apps/web/public ./public
RUN npm run build

FROM python:3.13.18-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV WEB_DIST_DIR=/app/web_dist

WORKDIR /app

COPY apps/bot/requirements.txt ./requirements.txt
COPY apps/bot/constraints.txt ./constraints.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY apps/bot/app ./app
COPY apps/bot/migrations ./migrations
COPY apps/bot/scripts ./scripts
COPY --from=web-build /web/dist ./web_dist

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
