# Dev-mode SPA container (Vite dev server with HMR). For production you'd `npm run build`
# and serve dist/ behind a reverse proxy that forwards /api/* to the API with the /api
# prefix stripped, and falls back to index.html for every other path (SPA routing).
FROM node:22-slim

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .

EXPOSE 5173
# --host so it is reachable from outside the container; proxy target via VITE_API_TARGET.
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
