# TYYOJ System Architecture Specification

## 1. High-Level Ingress and Routing Topology (Port 7729)

```
                      [ Client Browser / Cloudflared ]
                          (http://tyyoj-nginx:7729)
                                     │
                         Port 7729 (HTTP / WebSocket)
                                     ▼
                     ┌───────────────────────────────┐
                     │      Nginx Reverse Proxy      │
                     │  (tyyoj-infra / read-only)    │
                     └───────┬───────┬───────┬───────┘
                             │       │       │
               /api/         │       │       │ / & /docs/ & /static/
           /avatars/         │       │       └───────────────┐
         ┌───────────────────┘       │ /socket.io/           ▼
         ▼                           ▼               ┌───────────────┐
 ┌───────────────┐           ┌───────────────┐       │ /srv/tyyoj/   │
 │ tyyoj-backend │           │tyyoj-realtime │       │ frontend/dist │
 │  (Axum :8000) │           │(Socket.IO     │       │ + docs        │
 │  (Bridge:9999)│           │ :3000)        │       │ (+ tyyoj-docs)│
 └───────┬───────┘           └───────┬───────┘       └───────────────┘
         │                           │
         ├───────────────────────────┼───────────────────────┐
         │                           │ Redis-First           │ /api/media/
   TCP   │ :9999                     ▼                       │ & /camo/
  Bridge │                   ┌───────────────┐               ▼
         │                   │   Redis 7.4   │       ┌───────────────┐
         ▼                   │ Cache/RL/Pub  │       │  tyyoj-media  │
 ┌───────────────┐           └───────────────┘       │(KaTeX & Camo  │
 │  tyyoj-judge  │                   ▲               │ :8081)        │
 │ (Linux rlimit │                   └───────────────┴───────────────┘
 │  & /proc mon) │
 └───────────────┘           ┌───────────────┐
                             │ PostgreSQL 17 │ (internal only)
                             └───────────────┘
```

## 2. Ingress Port 7729 Mapping
- `/` -> `tyyoj-frontend` static SPA (`/srv/tyyoj/frontend/dist`, zero external CDNs, `/logo.webp`, `/favicon.ico`)
- `/docs/` -> Offline bilingual Docsify portal (`/srv/tyyoj/docs` + `tyyoj-docs` service)
- `/api/...` & `/avatars/...` -> `tyyoj-backend` (`:8000` internal only in production; REST API v2, Auth, Admin, WebP Avatars, Cloudflared lifecycle, Chunked Uploads)
- `/socket.io/...` -> `tyyoj-realtime` (`:3000` internal only; live submission updates & scoreboards backed by Redis)
- `/api/media/...` & `/camo/...` -> `tyyoj-media` (`:8081` internal only; offline KaTeX SVG renderer + HMAC Camo SSL image proxy with Nginx proxy caching)
- `/static/...` & `/media/...` -> Cached static & asset routes (`/srv/tyyoj/frontend/dist/assets/`, `/srv/tyyoj/backend/assets/`)

## 3. Redis-First & Internal Network Topology
- **Redis 7.4 (`tyyoj-redis`, DB `0` prod / DB `1` test):** Sliding-window rate limiting, distributed locks, single-flight response cache, Redis Streams priority queueing, Socket.IO pub/sub adapter, and KaTeX SVG cache. RabbitMQ is fully removed.
- **Production Podman Network (`tyyoj-net-prod`):** Services resolve cleanly by canonical DNS aliases (`postgres`, `redis`, `tyyoj-backend`, `tyyoj-judge`, `tyyoj-realtime`, `tyyoj-media`, `tyyoj-docs`, `tyyoj-nginx`). Managed `cloudflared` containers join `TYYOJ_CLOUDFLARED_NETWORK=tyyoj-net-prod` and proxy traffic to `http://tyyoj-nginx:7729`.
