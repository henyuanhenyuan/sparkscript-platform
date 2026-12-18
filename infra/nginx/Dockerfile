FROM node:22-alpine AS web
WORKDIR /src
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web ./
RUN npm run build

FROM nginx:stable-alpine
COPY --from=web /src/dist /usr/share/nginx/html
COPY infra/nginx/workbench-cache.conf /etc/nginx/workbench-cache.conf
COPY infra/nginx/nginx.conf /etc/nginx/conf.d/default.conf
