# syntax=docker/dockerfile:1
# The app is compiled once, on the machine that builds: compiling it for ARM under emulation can hang.
# What comes out is JavaScript, the same for every processor.
FROM --platform=$BUILDPLATFORM node:22-alpine AS base
RUN corepack enable && corepack prepare pnpm@10.34.3 --activate

FROM base AS deps
WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

FROM base AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# NEXT_PUBLIC_* values are inlined at build time. Empty: the API is on the same origin, behind
# the proxy in docker-compose.yml, so one image works on any host or domain.
ARG NEXT_PUBLIC_API_BASE_URL=""
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL NEXT_TELEMETRY_DISABLED=1
RUN pnpm build
# sharp resizes images, which is off (next.config.ts), and is built for one processor. Anything else
# like it would break the image for the other one, so it stops the build.
RUN rm -rf .next/standalone/node_modules/.pnpm/*sharp* \
    && test -z "$(find .next/standalone -name '*.node' -o -name '*.so' -o -name '*.so.*')"

FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
# The server only needs node. The package managers in the base image are never run here, and
# their bundled dependencies are what image scans flag, so they are left out.
RUN addgroup -S -g 10001 kubeiq && adduser -S -u 10001 -G kubeiq kubeiq \
    && rm -rf /usr/local/lib/node_modules /usr/local/bin/npm /usr/local/bin/npx \
       /usr/local/bin/corepack /opt/yarn-v* /usr/local/bin/yarn /usr/local/bin/yarnpkg
COPY --from=builder --chown=kubeiq:kubeiq /app/.next/standalone ./
COPY --from=builder --chown=kubeiq:kubeiq /app/.next/static ./.next/static
# Standalone output leaves out public/ (logo, Kubernetes icons)
COPY --from=builder --chown=kubeiq:kubeiq /app/public ./public
USER kubeiq
EXPOSE 3000
CMD ["node", "server.js"]
