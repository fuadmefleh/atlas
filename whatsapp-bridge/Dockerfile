# WhatsApp bridge sidecar (Baileys/WhatsApp Web session -> local HTTP API).
# Only started via the optional `whatsapp` compose profile.
FROM node:22-alpine

# better-sqlite3 is a native addon; musl (alpine) has no prebuilt binary, so it
# compiles at install time and needs a toolchain.
RUN apk add --no-cache python3 make g++

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --omit=dev

COPY . .

# The container reaches the Python backend over the internal Docker network, so
# it must bind all interfaces (bare-metal defaults to 127.0.0.1 in index.js).
# The API is gated by WHATSAPP_BRIDGE_SECRET and the port is never published.
ENV WHATSAPP_BRIDGE_HOST=0.0.0.0

EXPOSE 8017
CMD ["node", "index.js"]
