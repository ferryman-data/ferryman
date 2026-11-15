FROM node:22-slim@sha256:e9f565d32859f0cbfb52125eafe8be39390f24dac302dc3cdf566e8ba3ab21ee AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# Production: nginx serves dist/, forwards /api/* to $API_UPSTREAM with the /api prefix
# stripped, and falls back to index.html for every other path (SPA routing).
# Build it with `docker build --target web`.
FROM nginxinc/nginx-unprivileged:1.28-alpine@sha256:7377697a821c131a924a7105fafbe7414db4e9fcc77a6f08f776f33f141ec3f8 AS web

# The base's own packages, brought up to their distribution's fixes: the pinned base is rebuilt
# less often than Alpine fixes what is in it, and the release's scan fails on a fixable finding.
# As root, then back to the base's unprivileged user (uid 101).
USER root
RUN apk upgrade --no-cache
USER 101

ENV API_UPSTREAM=http://api:8000
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080

# Dev (the default target, so `docker compose` is unchanged): Vite dev server with HMR.
FROM build AS dev

EXPOSE 5173
# --host so it is reachable from outside the container; proxy target via VITE_API_TARGET.
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
