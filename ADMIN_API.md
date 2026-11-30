# 网站控制端 · 接入接口设计

> 配套代码：`web/api.py`、`web/auth.py`、`web/static/`、`qqcore/control.py`
> 默认**不挂载**，必须同时配置 `ADMIN_PASSWORD` + `ADMIN_SECRET` 才会出现 `/admin`。

---

## 1. 整体形态

```
浏览器 (https://bot.example.com/admin/)
   │  cookie 登录 / fetch + SSE
   ▼
Caddy / nginx  ──只放行两段路径──┐
   ├── /qqbot/callback ──────────► webhook_sign.py   平台回调（Ed25519 验签）
   └── /admin/* ────────────────► web/api.py         管理端（cookie / Bearer）
                                        │
                        ┌───────────────┼───────────────┐
                        ▼               ▼               ▼
                  ControlPlane      App.send()      App.store
                 事件/投递/审计     统一发送入口    会话状态
                        │               │               │
                        └────── Redis（多 worker 共享）──┘
```

**两条链路完全隔离**：平台回调只认 Ed25519 签名，管理端只认 cookie/Bearer；
反代不把 `/healthz`、`/docs`、其他路径放到公网。

---

## 2. 鉴权

### 登录
```http
POST /admin/api/auth/login
Content-Type: application/json

{"password": "..."}
```
成功返回 `{"ok":true,"ttl":43200}` 并种 cookie：
`qqadmin=<payload.sig>`，`HttpOnly` + `SameSite=Strict` + `Secure`（HTTPS）+ `Path=/admin`。
token 是 HMAC-SHA256 签名的过期时间，**无状态**，不依赖数据库 session。

### 脚本调用
```http
Authorization: Bearer <ADMIN_TOKEN>
```
可选配置 `ADMIN_TOKEN`；Bearer 路径不受 CSRF 头限制，适合运维脚本 / 监控系统。

### 三道门

| 门 | 作用 |
|---|---|
| `require()` | 所有 `/admin/api/*`（除 login/me）必须已认证，否则 401 |
| `ADMIN_ALLOW_WRITE` | 默认 `false` → 网站**纯只读观测**；写操作全部 403 |
| `X-Requested-With: XMLHttpRequest` | 写操作的 CSRF-lite 保护（跨站普通表单带不出自定义头） |

写操作还必须填 `reason`，并**强制写入审计日志**。

---

## 3. 接口一览

### 鉴权

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/admin/api/auth/login` | 密码登录，种 cookie |
| POST | `/admin/api/auth/logout` | 清 cookie |
| GET | `/admin/api/auth/me` | 登录态、是否可写、Redis 是否启用 |

### 只读观测（默认可用）

| 方法 | 路径 | 参数 | 返回 |
|---|---|---|---|
| GET | `/admin/api/overview` | — | 运行模式、沙箱、健康、6 个累计计数、事件类型 Top10、错误码 Top10、会话数 |
| GET | `/admin/api/events` | `limit`≤200, `type` | 最近事件（脱敏摘要） |
| GET | `/admin/api/deliveries` | `limit`, `unknown=true` | 投递记录，可只筛 `DeliveryUnknown` 待对账 |
| GET | `/admin/api/sessions` | `limit` | 会话列表（掩码 key + `ref` + 屏/状态/版本/TTL） |
| GET | `/admin/api/audit` | `limit` | 网站写操作审计 |
| GET | `/admin/api/config` | — | **白名单脱敏**配置 |
| GET | `/admin/api/screens` | — | 当前菜单定义与路由（只读） |
| GET | `/admin/api/stream` | — | SSE 实时事件流（`event` / `delivery` / `audit`） |

### 写操作（需 `ADMIN_ALLOW_WRITE=true`）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/admin/api/messages` | 发主动消息 / 召回消息，支持 `dry_run` |
| DELETE | `/admin/api/sessions/{ref}` | 清空一个会话状态 |

---

## 4. 关键接口细节

### `POST /admin/api/messages`

```json
{
  "kind": "c2c",
  "target": "A1B2C3D4E5F6...",
  "mode": "active",
  "text": "今晚 22:00 维护，请提前保存",
  "reason": "补发 11-30 维护通知",
  "dry_run": false
}
```

响应：
```json
{
  "ok": false,
  "code": 40034105,
  "retryable": false,
  "delivery_unknown": false,
  "reason": "平台业务错误 无主动消息权限",
  "note": "主动消息需权限且用户可关闭；失败不承诺送达"
}
```

**为什么只暴露 `active` / `wakeup`**：被动回复需要真实的 `msg_id` 或 `event_id`
加 `msg_seq`，网站手里没有、也不能伪造。所以接口明确拒绝 `passive`（400）。
`wakeup` 仅单聊可用，且额度是 4 个周期各 1 条。

校验规则：
- `target` 必须匹配 `^[A-Za-z0-9_\-]{8,128}$`（**OpenID，不是 QQ 号/群号**），防路径注入
- `text` 1–2000 字符
- `reason` 必填
- `dry_run=true` 只返回将要请求的端点与预览，不真发，但**仍写审计**

平台侧约束不会因网站而消失：用户可在资料卡关主动消息、群主需手动开
「机器人主动在群聊内发言」、Bot 30/60 qpm + 单关系 20 qpm 频控、每群每天 1000 条。
接口只返回「尝试结果」，不承诺送达。

### `GET /admin/api/config`

白名单字段：`sandbox / api_base / webhook_path / verify_webhook /
webhook_background / signature_tolerance / intents / redis_enabled / limits / write_enabled`。
**绝不返回** `app_secret`、`admin_password`、`admin_secret`、`admin_token`、
`redis_url`（可能含密码）、`access_token`。

### SSE

```
: connected

data: {"kind":"event","data":{...}}

: ping
```
每 15 秒心跳注释防中间设备断连。前端 `EventSource` 自动带 cookie。
多 worker 下靠 Redis pub/sub 频道 `qqcore:events` 广播；单 worker 走本地 fanout。
nginx 需 `proxy_buffering off`（配置里已加），Caddy 已设 `flush_interval -1`。

### 脱敏

- OpenID / 会话 key 一律 `mask()` 只留末几位
- 会话清空用 `ref = sha256(raw_key)[:16]`，前端拿不到原始 key
- 消息正文 `clip()` 截断，不落全文
- 审计参数里带 `target/openid/key` 的字段自动掩码

---

## 5. 错误码

| HTTP | 含义 |
|---|---|
| 400 | 参数校验失败（非法 OpenID、非法 mode、缺 reason、超长文本、非法 ref） |
| 401 | 未登录 / cookie 过期 / 密码错误 / Bearer 不匹配 |
| 403 | 只读模式、缺少 `X-Requested-With` 头 |
| 404 | 控制端未挂载（未配 `ADMIN_PASSWORD`/`ADMIN_SECRET`） |
| 503 | 登录时发现控制端未配置 |

平台业务错误不转成 HTTP 错误，原样放在响应体 `code` / `reason` 里，
便于运维直接对照官档错误码表（`40034105` 无权限、`40034128` 被动超限、
`40034100` 主动限频、`40054010` 未报备 URL 等）。

---

## 6. curl 示例

```bash
BASE=https://bot.example.com

# 登录并把 cookie 存起来
curl -c jar.txt -X POST "$BASE/admin/api/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"password":"你的ADMIN_PASSWORD"}'

# 概览
curl -b jar.txt "$BASE/admin/api/overview" | jq

# 实时事件流
curl -N -b jar.txt "$BASE/admin/api/stream"

# 预演（不真发）
curl -b jar.txt -X POST "$BASE/admin/api/messages" \
  -H 'Content-Type: application/json' \
  -H 'X-Requested-With: XMLHttpRequest' \
  -d '{"kind":"c2c","target":"用户openid","mode":"active",
       "text":"hello","reason":"联调","dry_run":true}'

# 脚本用 Bearer（不受 CSRF 头限制）
curl -H 'Authorization: Bearer <ADMIN_TOKEN>' "$BASE/admin/api/overview"
```

---

## 7. 安全基线

- 控制端**默认不挂载**；没配凭证时 `/admin` 直接 404
- 默认只读，`ADMIN_ALLOW_WRITE` 显式打开才能写
- cookie `HttpOnly` + `SameSite=Strict` + `Secure`；密码比较用 `compare_digest`
- `FastAPI` 关 `/docs` `/redoc` `/openapi.json`
- 反代只放行 `/qqbot/callback` 与 `/admin/*`，可再叠加一层网关 basic auth
- 所有写操作留审计（谁、何时、参数、结果）
- 建议给 `/admin` 单独限速 / 只对公司 IP 开放

---

## 8. 明确没做的（留扩展位）

| 想加 | 建议做法 |
|---|---|
| 菜单热更新 | 把 `SCREENS/ROUTES` 挪到 Redis Hash 或配置中心，`/screens` 改 PUT，带版本与灰度 |
| 用户/权限分级 | 现在只有一个管理员；接 OAuth / OIDC 后把 `actor` 换成真实身份 |
| 后台任务队列 | 目前 `asyncio.create_task`，进程重启丢事件；换 Redis Stream / Celery |
| 图表 | `/overview` 已有累计计数，前端加个按分钟时序指标即可 |
| 富媒体发送 | 补 `/v2/{users\|groups}/{openid}/files` 分片上传后再扩展 `/messages` |
| 多机器人 | ControlPlane 的 Redis key 加 `app_id` 前缀隔离 |

> 网站是**观测与运维入口**，不是业务入口。菜单逻辑、状态机、ACK 时序仍全在
> `main.py` / `qqcore/`；网站挂了不影响机器人收发消息。
