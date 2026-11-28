# The build stage runs on the machine that builds, whatever platform the image is for: dist/ is
# static files, the same for each, so the release's arm64 image needs no emulated npm.
FROM --platform=$BUILDPLATFORM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# Production: nginx serves dist/, forwards /api/* to $API_UPSTREAM with the /api prefix
# stripped, and falls back to index.html for every other path (SPA routing).
# Build it with `docker build --target web`.
FROM nginxinc/nginx-unprivileged:1.30-alpine@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03 AS web

# The base's packages brought up to their fixes: the pinned base is rebuilt less often than its
# packages are fixed, and the release's scan fails on a fixable finding.
# Alpine's come from the repositories the base keeps. nginx and its modules come from nginx.org's
# packages, which the base installs at one exact version and keeps no repository for: they are
# let move within their minor (the minor moves by hand, with the base's tag) and upgraded from
# nginx.org, whose key the base holds. The base's own nginx.conf and default.conf stay; the
# package's copies beside them are dropped.
# As root, then back to the base's unprivileged user (uid 101).
USER root
RUN sed -i -E 's/^(nginx[^=]*)=([0-9]+\.[0-9]+)\..*/\1~\2/' /etc/apk/world \
    && apk upgrade --no-cache -X "https://nginx.org/packages/alpine/v$(cut -d. -f1,2 /etc/alpine-release)/main" \
    && rm -f /etc/nginx/nginx.conf.apk-new /etc/nginx/conf.d/default.conf.apk-new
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
