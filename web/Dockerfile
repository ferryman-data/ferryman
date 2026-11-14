FROM node:22-slim AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# Production: nginx serves dist/, forwards /api/* to $API_UPSTREAM with the /api prefix
# stripped, and falls back to index.html for every other path (SPA routing).
# Build it with `docker build --target web`.
FROM nginxinc/nginx-unprivileged:1.28-alpine AS web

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
