# 限频/自刷/被拒：静默失败，不回复用户任何内容（设计文档 §9）
class SilentFail(Exception):
    """交付层捕获后直接 return，不发任何消息。"""
