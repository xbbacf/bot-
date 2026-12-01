# QQ 官方机器人 · 海边

一个跑在 QQ 官方开放平台 v2 接口上的机器人，两个部分：

1. **协议接入层**（`qqcore/`）：自己写的 Webhook/WebSocket 接入，不依赖 NoneBot 等框架；负责验签、op12 ACK、互动 ACK、token 刷新、被动回复锚点、限流、幂等。
2. **《海边》匿名社交模块**（`seaside/`）：群里的匿名社交玩法——名片、漂流瓶、心意往来、牵绊、余温、时间胶囊、墙、榜单。

另外带一个**网站控制台**（`/admin`），看事件、投递、会话，也可以发消息。

> 设计原则：只生产「关系 / 话题 / 记忆」，不生产数值；不接战斗、经营、等级、商店、金币。

---

## 目录

- [功能一览](#功能一览)
- [架构](#架构)
- [快速开始](#快速开始)
- [配置项](#配置项)
- [开放平台后台配置](#开放平台后台配置)
- [指令手册](#指令手册)
- [按钮与二级菜单](#按钮与二级菜单)
- [数据库](#数据库)
- [运维](#运维)
- [测试](#测试)
- [常见问题](#常见问题)
- [安全](#安全)

---

## 功能一览

### 海边（匿名社交）

| 模块 | 内容 |
|---|---|
| 名片 | 平台 ID 注册后生成固定名片号（`#A8F3K`），可改名、写简介；风评、牵绊、余温、回响都在名片上 |
| 漂流瓶 | 投瓶（50 字内，每天 3 次）→ 别人捞（每天 5 次）→ 回一句 → 回音自取；放回海里；旧句重逢 |
| 时间胶囊 | 写给 3/7/30 天后的自己，到期后打开名片自动出现（不主动推送） |
| 心意 / 往来 | 问候 +1、赠礼 +3、邀约 +2、致意 +1，单人每天 3 次；被拒绝不掉任何东西 |
| 牵绊 | 发起 → 对方同意/拒绝 → 单方解除（7 天冷却，可撤销）；亲密值 0–9999 |
| 余温 | 解除冷却结束后留下记录，可「重燃」重新申请，新关系从 80 起 |
| 回响 / 旧事 / 倒影 | 旧往来随机翻出；旧事仅本人可见；称号由别人的行为生成 |
| 群体 | 风声（随机播报）、海况（今日群发言数）、海图（统计）、榜单（牵绊榜 + 人气榜） |
| 墙 | 悄悄话墙、匿名祝愿、匿名感谢、失物招领（都不留署名） |
| 身份 | 匿名、低潮两种状态；注销会清空本人全部数据 |

### 协议接入层

- Webhook（推荐服务器）与 WebSocket（本地调试/无公网）两种模式
- Ed25519 验签、op13 回调挑战、op12 ACK；互动事件 3 秒内 `PUT /interactions/{id}`
- 被动回复：消息事件带 `msg_id + msg_seq`，互动事件带 `event_id`（**用错锚点平台直接 40034027**）
- 多 worker 安全：Redis 原子幂等 + 双窗口限流 + `msg_seq` 分配
- 网站控制台：cookie/Bearer 鉴权、默认只读、写操作留审计、全链路脱敏

---

## 架构

```
QQ 平台 ──HTTPS 回调──> Caddy ──> uvicorn(2 workers) ──> main.App
                                                   ├─ qqcore/  协议接入
                                                   └─ seaside/ 海边业务
                                                   └─ redis    状态/控制面
                                                   └─ SQLite   海边数据
管理员 ──HTTPS──> Caddy ──> /admin 控制台
```

事件流：`验签 → 立刻回 op12 → 后台任务 → main.App.handler → 海边/bus`。

---

## 快速开始

### 本地（WebSocket，不开公网）

```bash
python3.11+ -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-server.txt
cp .env.example .env          # 填 QQ_APP_ID / QQ_APP_SECRET
.venv/bin/python main.py ws   # 出站长连
```

### 服务器（Webhook + HTTPS）

需要：固定公网 IP、已解析的域名、80/443 可达。

```bash
# 1. 代码与依赖
git clone <repo> /opt/qqbot-core && cd /opt/qqbot-core
python3.11+ -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-server.txt

# 2. 配置
cp .env.server .env        # 按「配置项」一节填写
chmod 600 .env

# 3. Redis（多 worker 必装）
apt/dnf install redis && systemctl enable --now redis

# 4. 反代（Caddy 自动 HTTPS，模板在 deploy/Caddyfile）
#    或 systemd + nginx（deploy/qqbot.service、deploy/nginx.conf）

# 5. 起服务
systemctl enable --now qqbot

# 6. 自检
curl -s http://127.0.0.1:8080/healthz     # {"ok":true,"redis":true}
```

不用 Docker 也行；要用 Docker 见 `docker-compose.yml`（app + redis + caddy 三件套）。

---

## 配置项

`.env` 全部配置（`.env.example` 为本地模板，`.env.server` 为服务器模板）：

| 变量 | 必填 | 说明 |
|---|---|---|
| `QQ_APP_ID` | 是 | 开放平台机器人 AppID |
| `QQ_APP_SECRET` | 是 | AppSecret，验签与取 token 都用它 |
| `QQ_IS_SANDBOX` | 否 | 沙箱期 `true`，提审上线后改 `false` |
| `QQ_API_BASE` | 否 | 默认 `https://api.bot.qq.com` |
| `QQ_WEBHOOK_PATH` | 否 | 回调路径，默认 `/qqbot/callback`，必须与后台一致 |
| `QQ_VERIFY_WEBHOOK` | 否 | 保持 `true`，别关 |
| `QQ_WEBHOOK_BACKGROUND` | 否 | `true`＝先 ACK 再跑业务（防重投） |
| `QQ_SIGNATURE_TOLERANCE` | 否 | 验签时间戳容差，默认 300 秒；服务器必须开 NTP |
| `QQ_REDIS_URL` | 多 worker 必填 | 如 `redis://127.0.0.1:6379/0` |
| `HOST` / `PORT` | 否 | 服务监听，默认 `0.0.0.0:8080`；上反代时建议 `127.0.0.1` |
| `BOT_DOMAIN` | 服务器 | 反代域名，Caddy 申请证书用 |
| `ADMIN_PASSWORD` | 控制台 | 登录密码 |
| `ADMIN_SECRET` | 控制台 | cookie 签名密钥（别复用 AppSecret） |
| `ADMIN_ALLOW_WRITE` | 否 | 默认 `false` 只读；`true` 才能网页发消息/清会话 |
| `ADMIN_COOKIE_SECURE` | 否 | HTTPS 下保持 `true`；本地 http 调试改 `false` |
| `ADMIN_TOKEN` | 否 | 脚本用 Bearer token |
| `ADMIN_SESSION_TTL` | 否 | 登录有效期（秒），默认 43200 |
| `ADMIN_LOG_SIZE` | 否 | 环形日志保留条数，默认 500 |
| `SEASIDE_DB` | 否 | 海边数据库路径，默认 `data/seaside.db` |

海边业务参数在 `seaside/config.py`（投瓶/捞瓶次数、字数上限、冷却时间、亲密值档位），改数值不用改逻辑。

---

## 开放平台后台配置

1. **开发设置 → 回调地址**：`https://你的域名/qqbot/callback`
   - 必须 HTTPS、域名解析到服务器、端口 80/443/8080/8443
   - 保存时平台会发 op13 挑战，服务端自动回签名
2. **事件订阅**（Webhook 模式不看 intents，必须在后台勾）：
   - `C2C_MESSAGE_CREATE`（私聊）
   - `GROUP_AT_MESSAGE_CREATE`（群 @）
   - `GROUP_MESSAGE_CREATE`（群全量，需群主在群设置里开「获取群内全部消息」）
   - `INTERACTION_CREATE`（按钮点击）
3. **IP 白名单**：填**出站**公网 IP（`curl ifconfig.me`），最多 50 个单 IPv4
4. **沙箱配置**：沙箱群 / 单聊体验号，先把测试跑通再提审上线
5. 提审上线后把 `QQ_IS_SANDBOX` 改为 `false`

**按钮权限注意**：自定义按钮的 `action.permission.type` 是必填（0 指定用户 / 1 仅管理者 / 2 所有人）。不传默认按「仅管理者」，普通用户点了会弹「无权限操作」，请求根本到不了服务器。本项目统一用 `2`。

---

## 指令手册

私聊、群 @、群全量都能用；不带斜杠也认（带参数的命令在群全量里建议带 `/`）。

| 指令 | 作用 |
|---|---|
| `/我的` 或 `我的` | 看名片 |
| `/菜单` 或 `菜单` | 打开菜单 |
| `/帮助` | 指令总表 |
| `/投瓶 内容` | 投一个瓶（≤50 字，每天 3 次） |
| `/捞瓶` | 捞一个瓶（每天 5 次） |
| `/回 内容` | 回手里那个瓶（每天 3 次） |
| `/放回` | 把瓶放回海里 |
| `/看回音` | 看谁回了你的话，可「相识」 |
| `/瓶迹` | 投了几个、被捞几次、收到几个回应 |
| `/时间胶囊 7 内容` | 写给 7 天后的自己（3/7/30） |
| `/往来 问候 #A8F3K` | 问候/赠礼/邀约/致意 |
| `/心意 [#A8F3K]` | 看你留心的人 |
| `/牵绊` | 看牵绊列表（带编号） |
| `/发起绑定 #A8F3K [知己\|搭档\|宿敌\|引路人]` | 申请牵绊 |
| `/同意 编号` `/拒绝 编号` `/解除 编号` `/撤销 编号` | 处理牵绊 |
| `/余温` | 结束关系的记录，可重燃 |
| `/回响` | 随机翻出一段旧事 |
| `/旧事` | 仅自己可见的旧记录 |
| `/倒影` | 看称号；攒够 5 条回响可合成旧事 |
| `/风声` | + 随机播报 |
| `/海况` | 今日群发言数 |
| `/海图` | 全服统计 |
| `/榜单` | 牵绊榜 + 人气榜 |
| `/海规` | 五条规则 |
| `/上墙 内容` `/祝愿 内容` `/感谢 内容` `/失物 内容` | 贴到墙上（≤50 字） |
| `/墙` | 看墙 |
| `/匿名` `/低潮` | 切换状态 |
| `/改名 名字` `/简介 内容` | 改名片 |
| `/我的海` | 我的统计 |
| `/我的数据` | 我的全部数据 |
| `/注销 确认` | 清空本人全部数据 |

### 注册

第一次触发机器人时只显示欢迎卡，必须点「📝 注册名片」并输入 1–12 字的名字才能用其他功能。

**名片全局唯一，一个 QQ 号只有一张**：平台 ID（openid）绑定的名片号固定不变，换群、换私聊都用同一张名片，在 A 群注册过，去 B 群直接就可用，不会再要求注册。

> 身份判断只看 `openid`，不看 `(openid, 来源群)`。早期版本按「群」隔离身份，同一个号在不同群会各注册一次；如果数据库是那一版建的，跑一次迁移把重复档案合并：
> ```
> systemctl stop qqbot
> sudo -u qqbot sqlite3 data/seaside.db ".backup /root/seaside-backup.db"   # 安全备份（含 WAL）
> sudo -u qqbot .venv/bin/python3 -m seaside.migrate data/seaside.db
> systemctl start qqbot
> ```
> 迁移规则：名片号用最早那张（最先绑定的最稳定），名字用他自己输入过的（自动名「旅人XXXX」会被替换），瓶子/回音/牵绊/墙/胶囊/往来/每日计数全部搬过去，可重复执行。

> 备份千万别只 `cp` 一个 `seaside.db`：WAL 模式下最新数据还在 `seaside.db-wal` 里，只拷主文件会拿到旧快照，删掉 WAL 就等于丢数据。用上面的 `.backup` 命令，或者停服后主文件和 `-wal`、`-shm` 一起拷。

---

## 按钮与二级菜单

群内回复会在正文前自动 @ 触发者：`<qqbot-at-user id="member_openid" />`。平台规定 @ 标签只能写在 markdown 内容里（`msg_type=2`），放进纯文本不解析；私聊不 @。注意判断条件是「有没有 `group_openid`」，不能只看事件 `kind`——群里点按钮走的是 `INTERACTION_CREATE`，`kind=interaction`，只看 `kind=group` 会让所有菜单/二级页漏 @。

**名片页**（`/我的`）只有两个按钮：`🌊 打开菜单`、`⚙ 设置`。

**菜单页**（`/菜单`）6 个分类，每个分类进去是二级页：

```
🍾 漂流瓶：投瓶 / 捞瓶 / 看回音 / 瓶迹 / 时间胶囊
🪢 关系：往来 / 心意 / 牵绊 / 发起绑定 / 相识记录 / 余温
🎐 记忆：回响 / 旧事 / 时间胶囊 / 倒影
🌊 群体：风声 / 海况 / 海图 / 榜单 / 墙 / 海规
🪪 我：名片 / 改名 / 简介 / 我的海
⚙ 设置：匿名 / 低潮 / 我的数据 / 注销 / 帮助 / 海规
```

需要输入的功能都是「点按钮 → 机器人问一句 → 直接打字」，不用记指令格式：

| 按钮 | 问什么 | 你发什么 |
|---|---|---|
| 🍾 投瓶 | 想说什么？50 字以内 | 一句话 |
| ✍ 回一句 | 回一句给对方 | 一句话 |
| ✏ 改名 | 新名字 1~12 字 | 名字 |
| 📝 简介 | 简介 1~30 字 | 一段话 |
| ⏳ 3/7/30 天 | 写给 N 天后的自己 | 一句话 |
| 🧱 上墙 / ✨ 祝愿 / 🙏 感谢 / 🧦 失物 | 各一句提示 | 一句话 |
| ✉️ 发起绑定 | 选人面板，点关系类型直接发 | — |

待输入状态 5 分钟有效；发 `/` 开头的指令不会被当作输入内容。

---

## 配图

面板顶图、名片卡都接了；图片走平台 markdown 语法 —— 尺寸写在 alt 里：
`![海边 #900px #453px](https://你的域名/static/seaside/main.jpg)`。

三个前提，缺一个就自动降级成纯文字（不会报错，也不会少功能）：

1. **公网可访问的 URL**：平台收到消息后自己去下载转存，所以服务器要能对外提供静态文件。
   仓库里的 `deploy/Caddyfile` 已经加了只读路由：
   ```
   handle_path /static/* {
       root * {$SEASIDE_STATIC_DIR:/opt/qqbot-core/static}
       file_server
   }
   ```
   `handle_path` 会去掉 `/static` 前缀，所以 `https://域名/static/seaside/main.jpg`
   对应磁盘上的 `<静态目录>/seaside/main.jpg`。用 `handle` + `root` 会多拼一层 `/static`，404。
2. **Caddy 进程能读到**：静态目录要 `755`，文件 `644`。不要把整个项目目录开权限，
   放到独立的 `/srv/qqbot-static`，应用目录继续 `700`。
3. **中文字体**（只有名片卡需要）：`dnf install -y google-noto-sans-cjk-ttc-fonts`，
   默认找 `/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc`（ttc 索引 2 = 简体字形）。

开关：

```
SEASIDE_STATIC_URL=https://你的域名/static   # 留空 = 完全不发图
SEASIDE_STATIC_DIR=/srv/qqbot-static          # 静态目录，也是名片卡的输出目录
SEASIDE_CARD_FONT=...                         # 可选，指定中文字体文件
```

图从哪来：`static/seaside/*.jpg` 是把原图压小后的产物（横版 1200×604，合计约 1 MB），
原图 zip 不入库。要重新生成：

```
python3 tools/build_images.py <原图目录> static/seaside
```

映射（面板 → 图）：

| 面板 | 图 | 面板 | 图 |
|---|---|---|---|
| 菜单 | main（整页只发这一张，不配文字） | 捞瓶结果 | bottle_result |
| 名片 | card_base（PIL 叠字，动态生成） | 看回音 | echo |
| 漂流瓶 | bottle | 时间胶囊 | capsule |
| 关系 | rel | 余温 | warmth |
| 记忆 | memory | 海图 | map |
| 群体 | stars | 牵绊 | bond_card |
| 设置 | night | 墙 | beacon |
| 注册欢迎 | dawn | 注销确认 | farewell |

**为什么只有名片是动态图**：聊天里的文字本身就是矢量渲染，能选中能复制；
把文字烤进 JPEG 只会更糊，还要为每条消息生成一张图。所以只有「它就是一张卡」的名片
用 PIL 叠字（`seaside/cards.py`），其他面板都是干净顶图 + 文字，换文案不用改图。
名片卡按内容哈希缓存，同一份数据复用同一张图；渲染失败自动退回纯文字。

**菜单页只有一张图**：标题、分类介绍、情绪句全部不发了，导航全靠下面的按钮，图就是那张
主海景。没配图床时会退回文字版菜单（分类介绍照旧），不会出现空消息。

**按钮封面用不了**：QQ 的键盘按钮只认纯文字 label，不支持图片；方形封面（17–20）暂时没地方
放，先不入库。

---

## v2 新玩法（在原有实现上增量接入）

设计文档 v2 的七个维度里，凡是和现有功能重复的都没重复做；只补了新的：

**时间 / 氛围**
- 海况按真实时间算：24 节气（当天及前后一天）、月相、季节事件（候鸟季/涨潮月/回游季）、23:00–01:00 雾夜
- 海况指令会带节气文案；雾夜时额外提示「捞到的话暂时没有来处」

**空间维度（漂流瓶）**
- 近海（本群）/ 远海（所有群）：远海要等下一场潮（0 点 / 12 点）才漂出去，近海立即入海
- 浅滩 / 深海：字写满 30 或带情绪词就是深海，捞的时候要点「潜深海」
- 暗礁：投瓶 3% 概率定向搁浅给最近遇见过的人
- 盲盒瓶：连投的人自己也不知道去近海还是远海

**仪式**
- 生日：`/生日 03-14`，那天回来会收到一句「海记得」
- 海葬旧句：`/海葬` 列出自己投过的话，点一句让它沉下去，之后谁也捞不到
- 告别语：解除牵绊时可以留一句，进对方待取

**协作**
- 点灯：`/点灯 #名片号` 或选人面板；对方回来只知道「今晚有盏灯为你亮着」，不说是谁
- 合写一句：`/合写 一句`，三个人凑满自动变成一条风声
- 接力瓶：捞到瓶子后点「接力」续一句，瓶子继续漂，链数累加

**自我**
- 心情印记：`/心情 晴|雾|雨`，只影响配图，6 小时过期，不留档
- 沉默权：`/只投` `/只捞` `/都行`，互相会拦住对方动作
- 我的潮汐：`/我的潮汐` 按时间线看自己投过的话（等潮/在海里/封着/已海葬）

**系统**
- 海规共创：`/提议 一句`，三个人 `/我守 编号` 就生效
- 彩蛋口令：群里直接说「晚安 / 早安 / 在吗 / 我回来了」会有回应
- 海的低语：菜单页 10% 概率多一句

**待领事件总线（关键机制）**
官方机器人没有主动推送权限，所有「到点触发」都不 push：写进 `inbox`，等这个人下次主动触发时结算，一次最多带 2 条并进同一条回复。胶囊到期、牵绊解除、点灯、生日、封瓶到点、远海入海都走这条路（`seaside/engine.py` 的 `settle()`）。

**面板**：菜单第五行新增四个聚合页 —— 🕰时空 / ✨仪式 / 🤝共写 / 🪞自我，新玩法按类收进去，主面板不膨胀。

---

## 封存说明（v1.0 · 2026-12-01）

这个仓库是「海边」QQ 机器人第一阶段的**完整封存版**：代码、文档、测试、部署模板、配图都在里面，可以直接按上文重新部署一套。

- 代码：`main.py` + `qqcore/`（协议层）+ `seaside/`（玩法）+ `web/`（控制台）
- 数据：`data/seaside.db`（SQLite WAL）**不在仓库里**，服务器上另做了备份；恢复方法见「数据库」一节
- 测试：`python3 -m unittest discover -s tests` → 108 项
- 环境：Python 3.12 / Webhook + Caddy HTTPS / systemd
- 封存后线上服务继续运行；要停：`systemctl stop qqbot`

**封存时已知的未做项**（留档，不阻塞）：
1. 匿名同桌、一页合写（设计文档标为远期，实时匿名审核成本高）
2. 内容审核仍是占位词表，正式上线前要换成真实敏感词 + 图片审核 + 举报入口
3. 举报入口、纪念日/重逢日、不回应日

## 数据库

海边用 SQLite（`data/seaside.db`），WAL 模式，2 worker 并发安全。

| 表 | 内容 |
|---|---|
| `account` | 名片（uid、名字、简介、称号、状态） |
| `identity` | openid → 名片映射（一个 openid 多行，每行一个场景，但都指向同一张名片） |
| `bottle` / `echo` | 漂流瓶 / 回音 |
| `pending_pick` | 手里正拿着的瓶子 |
| `relation` | 单向心意 |
| `bond` | 牵绊（pending/active/dissolving/ended/expired） |
| `capsule` | 时间胶囊 |
| `wall` | 墙（wall/wish/thanks/lost） |
| `older` | 旧事 / 余温 / 回响 |
| `daily` | 每日限频计数 |
| `meet` | 见过的人（往来候选、同频判定） |
| `pending_input` | 待输入状态 |
| `group_activity` | 群发言计数 |

备份：`sqlite3 data/seaside.db ".backup data/backup.db"`，或直接停服复制 `.db` 三个文件。

---

## 运维

```bash
systemctl status qqbot            # 服务状态
journalctl -u qqbot -f            # 实时日志
systemctl restart qqbot           # 重启（改完 .env 必须重启）
systemctl status caddy redis      # 反代 / 状态层
```

升级：`git pull && .venv/bin/pip install -r requirements*.txt && systemctl restart qqbot`（SQLite 表结构用 `CREATE TABLE IF NOT EXISTS` 自动补齐）。

健康检查：`/healthz`（仅内网，Caddy 不放行）。

---

## 测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

- `test_core.py`：协议层（验签向量、ACK 顺序、被动锚点、限流）
- `test_server.py`：部署断言（/docs 关闭、健康检查）
- `test_web.py`：控制台鉴权与脱敏
- `test_seaside.py`：海边全流程（注册、投捞回、牵绊、按钮、限频）

> 测试会读当前目录的 `.env`，在服务器上跑会出现 Redis/真实配置干扰。建议在干净目录跑，或临时改名 `.env`。

---

## 常见问题

| 现象 | 排查 |
|---|---|
| 回调保存失败「签名校验不通过」 | `.env` 里的 AppSecret 是否为真实值；服务是否重启 |
| 全部回调 401 | 服务器时间漂移（开 NTP）；反代是否改写了 body |
| 机器人不回消息 | 事件订阅没勾；`40034027`＝被动锚点用错（消息用 msg_id，互动用 event_id） |
| 按钮点击「无权限操作」 | 按钮 `action.permission` 缺失或不是 2 |
| 群里有按钮但点了没反应 | 群内互动必须回群端点（本项目已修，见 `Inbound.target`） |
| 调 OpenAPI 失败但回调正常 | IP 白名单填的是不是出站 IP |
| 重复回复 / 超频 | 多 worker 没配 `QQ_REDIS_URL` |
| 代码里改完没生效 | 忘了 `systemctl restart qqbot` |

---

## 安全

- `.env` 权限 600，`.gitignore` 已排除；**永远不要把真实 AppSecret 提交进仓库**
- 控制台默认只读；写操作要显式开 `ADMIN_ALLOW_WRITE=true` 并留审计
- `/docs`、`/openapi.json`、`/healthz` 对外 404；Caddy 只放行 `/qqbot/callback` 与 `/admin/*`
- 海边全部数据只在这台服务器上；用户可 `/注销 确认` 清空
- 建议服务器只开 22/80/443，关掉多余端口；SSH 用密钥登录

---

## 更新记录

| 日期 | 内容 |
|---|---|
| 2026-11-30 | 首个版本：协议接入层 + 海边全部功能 + 控制台 + 95 条测试 |
| 2026-11-30 | 修复：群内互动回错对象、按钮 permission 缺失、被动回复锚点、余温重燃唯一约束 |
| 2026-11-30 | 新增注册门槛、名片与菜单分离、对话式输入、二级菜单 |
| 2026-11-30 | 群内回复自动 @ 触发者（`<qqbot-at-user id="..." />`，必须走 markdown） |
| 2026-11-30 | 修复：点按钮出来的菜单/二级页漏 @（互动事件 kind=interaction，改按 group_openid 判断） |
| 2026-11-30 | 名片改为全局唯一：一个 openid 一张名片，换群不再重复注册；新增 `seaside.migrate` 合并历史重复档案 |
| 2026-11-30 | 接入场景图：面板顶图 + PIL 生成名片卡；`tools/build_images.py` 压图，Caddy `/static` 只读路由 |
| 2026-11-30 | 菜单页改成「菜单名 + 一张主海景图 + 一句随机文案 + 按钮」，六行分类介绍删掉；没图时退回文字菜单 |
| 2026-11-30 | 接入设计文档 v2：潮汐/节气/月相、近远海与深海、暗礁与盲盒、点灯/合写/接力、海葬/生日/告别语、心情印记/沉默权/我的潮汐、海规共创、彩蛋、待领事件总线 |
| 2026-12-01 | 封存 v1.0：补封存说明，打标签 `v1.0.0-archive` |
