"""配置层。所有可变项集中在这里，业务层不读环境变量。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: str = ".env") -> None:
    """极简 .env 加载：不引入额外依赖；已存在的环境变量优先（方便容器覆盖）。"""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


@dataclass
class Settings:
    app_id: str
    app_secret: str

    # [D1·官档] API 调用指南 https://bot.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html
    # 统一 host；旧 api.sgroup.qq.com 仅为兼容保留，不要新写进代码
    api_base: str = "https://api.bot.qq.com"
    # [D1·官档] 获取访问凭证 .../dev-prepare/access-token.html
    token_url: str = "https://api.bot.qq.com/app/getAppAccessToken"

    # [D2·官档] 事件订阅与通知 .../dev-prepare/interface-framework/event-emit.html
    # 只做群聊 + 单聊：GROUP_AND_C2C_EVENT(1<<25) + INTERACTION(1<<26)
    # 切勿顺手打开 at_messages(1<<30) 等频道位，未授权会让网关直接断连
    intents: int = (1 << 25) | (1 << 26)
    shard: tuple[int, int] = (0, 1)

    # [D3·官档] Webhook 方式 .../dev-prepare/interface-framework/webhook.html
    # 后台填的回调地址路径必须与这里完全一致（建议精确匹配，别用通配反代）
    webhook_path: str = "/qqbot/callback"
    verify_webhook: bool = True
    signature_tolerance: int = 300  # 秒，验签时间戳容差 → 服务器必须开 NTP 时间同步
    # 服务器部署：验签通过立刻回 op12，业务丢后台任务，避免回调超时被重投
    webhook_background: bool = True

    sandbox: bool = True
    host: str = "0.0.0.0"
    port: int = 8080
    # 多 worker / 多容器时必须填 Redis，否则内存版去重与限流各进程独立会失效
    redis_url: str | None = None

    # ---- 网站控制端（web/）----
    # 登录密码 + cookie 签名密钥；两者都必须设置，否则控制端整体不挂载
    admin_password: str | None = None
    admin_secret: str | None = None
    # 脚本/自动化用的 Bearer Token，可选
    admin_token: str | None = None
    # 默认只读观测；要允许网站发消息/清会话必须显式打开
    admin_allow_write: bool = False
    admin_cookie_secure: bool = True
    admin_session_ttl: int = 43200  # 12h
    # 事件/投递/审计环形日志保留条数
    admin_log_size: int = 500

    # [D6·官档] 消息收发概述 .../server-inter/message/overview.html
    bot_qpm: int = 30          # 未认证 30；企业/个人认证后可改 60
    target_qpm: int = 20       # 单关系维度硬限制
    max_reply_per_event: int = 4   # 单聊被动回复上限；群聊可放宽到 5
    session_ttl: int = 300

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        missing = [k for k in ("QQ_APP_ID", "QQ_APP_SECRET") if not os.environ.get(k)]
        if missing:
            raise SystemExit(
                f"缺少环境变量 {', '.join(missing)}；"
                "请先 cp .env.example .env 并填写开放平台的 BotAppID / AppSecret"
            )
        return cls(
            app_id=os.environ["QQ_APP_ID"],
            app_secret=os.environ["QQ_APP_SECRET"],
            sandbox=os.getenv("QQ_IS_SANDBOX", "true").lower() == "true",
            api_base=os.getenv("QQ_API_BASE", "https://api.bot.qq.com"),
            verify_webhook=os.getenv("QQ_VERIFY_WEBHOOK", "true").lower() == "true",
            webhook_background=os.getenv("QQ_WEBHOOK_BACKGROUND", "true").lower() == "true",
            webhook_path=os.getenv("QQ_WEBHOOK_PATH", "/qqbot/callback"),
            signature_tolerance=int(os.getenv("QQ_SIGNATURE_TOLERANCE", "300")),
            redis_url=os.getenv("QQ_REDIS_URL") or None,
            admin_password=os.getenv("ADMIN_PASSWORD") or None,
            admin_secret=os.getenv("ADMIN_SECRET") or None,
            admin_token=os.getenv("ADMIN_TOKEN") or None,
            admin_allow_write=os.getenv("ADMIN_ALLOW_WRITE", "false").lower() == "true",
            admin_cookie_secure=os.getenv("ADMIN_COOKIE_SECURE", "true").lower() == "true",
            admin_session_ttl=int(os.getenv("ADMIN_SESSION_TTL", "43200")),
            admin_log_size=int(os.getenv("ADMIN_LOG_SIZE", "500")),
            # 群成员事件（1<<24）是「内邀/需平台授权」的位：开着没授权会 4014 断连，
            # 所以默认关；需要欢迎语/入群申请推送时再显式打开。
            intents=((1 << 25) | (1 << 26)
                     | ((1 << 24) if os.getenv("QQ_INTENT_GROUP_MEMBER", "false").lower() == "true" else 0)),
            host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "8080")),
        )
