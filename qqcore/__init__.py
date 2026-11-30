"""qqcore：QQ 官方机器人 API v2 自研接入层（不依赖任何机器人框架）。

分层编号与官档标注索引见 README.md「标注后怎么用」。
"""
from .config import Settings
from .events import EventBus, Inbound, normalize
from .sender import Sender
from .session import Store
from .token import TokenManager
from .webhook_sign import Signer, make_router

__all__ = [
    "Settings", "TokenManager", "Gateway", "Signer", "make_router",
    "Inbound", "normalize", "EventBus", "Store", "Sender",
]


def __getattr__(name):
    if name == "Gateway":
        from .gateway import Gateway
        return Gateway
    raise AttributeError(name)
