"""
控制端鉴权（无状态，不依赖数据库 session）。

三道门：
  1. 密码登录 → HttpOnly + SameSite=Strict + Secure cookie（HMAC 签名，带过期时间）
     或脚本用 Authorization: Bearer <ADMIN_TOKEN>
  2. 写操作默认关闭：ADMIN_ALLOW_WRITE=true 才放行（网站默认只读观测）
  3. 写操作要求 X-Requested-With: XMLHttpRequest（CSRF-lite）+ 每个操作留审计

AppSecret / access_token 永不参与控制端鉴权，也不下发到前端。
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

from fastapi import HTTPException, Request

COOKIE_NAME = "qqadmin"


def _sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_token(secret: str, ttl: int) -> str:
    payload = f"{int(time.time()) + ttl}.{hmac.new(secret.encode(), str(time.time_ns()).encode(), hashlib.sha256).hexdigest()[:12]}"
    return f"{payload}.{_sign(secret, payload)}"


def verify_token(secret: str, token: str | None) -> bool:
    if not token or token.count(".") != 2:
        return False
    payload, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(_sign(secret, payload), sig):
        return False
    try:
        exp = int(payload.split(".", 1)[0])
    except ValueError:
        return False
    return exp > time.time()


class AdminAuth:
    def __init__(self, settings) -> None:
        self.s = settings
        self.enabled = bool(
            settings.admin_password and settings.admin_secret
        )

    def login_ok(self, password: str) -> bool:
        # 密码可能带中文/全角字符（手机输入法常见），str 直接比会抛
        # TypeError: comparing strings with non-ASCII characters is not supported
        # 统一转成 UTF-8 字节再比，长度不等直接失败。
        expected = (self.s.admin_password or "").encode("utf-8")
        given = password.encode("utf-8", "surrogatepass")
        if len(given) != len(expected):
            return False
        return hmac.compare_digest(given, expected)

    def cookie_kwargs(self) -> dict[str, Any]:
        return dict(
            key=COOKIE_NAME, httponly=True, samesite="strict",
            secure=self.s.admin_cookie_secure,
            max_age=self.s.admin_session_ttl, path="/admin",
        )

    def actor(self, request: Request) -> str | None:
        """返回操作者标识；None 表示未认证。"""
        if not self.enabled:
            return None
        bearer = request.headers.get("Authorization", "")
        if bearer.startswith("Bearer ") and self.s.admin_token:
            if hmac.compare_digest(bearer[7:], self.s.admin_token):
                return "token:script"
        if verify_token(self.s.admin_secret, request.cookies.get(COOKIE_NAME)):
            return "cookie:admin"
        return None

    def require(self, request: Request) -> str:
        actor = self.actor(request)
        if not actor:
            raise HTTPException(401, "未登录或登录已过期")
        return actor

    def require_write(self, request: Request) -> str:
        actor = self.require(request)
        if not self.s.admin_allow_write:
            raise HTTPException(403, "控制端处于只读模式；需设置 ADMIN_ALLOW_WRITE=true")
        # Bearer 脚本调用不受 CSRF 头限制
        if not actor.startswith("token:") and \
                request.headers.get("X-Requested-With") != "XMLHttpRequest":
            raise HTTPException(403, "缺少 X-Requested-With 头（CSRF 保护）")
        return actor
