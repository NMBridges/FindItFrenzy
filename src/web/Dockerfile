# Build the static client. The nginx stage is the only thing that ships.
FROM node:22-alpine AS build
WORKDIR /web
COPY src/web/package.json ./
RUN npm install
COPY src/web .
RUN npm run build

# Serves the built files and proxies /api/ to the gateway. It does not contain the API.
FROM nginx:1.27-alpine
COPY src/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /web/dist /usr/share/nginx/html
