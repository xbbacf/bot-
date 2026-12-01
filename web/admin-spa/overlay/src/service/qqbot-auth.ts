/**
 * 控制台的登录相关请求（同源 cookie 鉴权，不走框架的 token 封装）。
 */
const BASE = '/admin/api';

export async function fetchLoginPassword(password: string): Promise<{ ok: boolean; message: string }> {
  try {
    const res = await fetch(`${BASE}/auth/login`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password })
    });
    if (res.ok) {
      const body = await res.json().catch(() => ({}));
      return { ok: Boolean(body.ok ?? true), message: '' };
    }
    const body = await res.json().catch(() => ({}));
    return { ok: false, message: body?.detail || '密码不正确' };
  } catch (e: any) {
    return { ok: false, message: e?.message === 'Failed to fetch' ? '连不上服务器，检查网络后重试' : e?.message || '网络错误' };
  }
}

export async function fetchMe(): Promise<{ authenticated: boolean; [key: string]: any }> {
  try {
    const res = await fetch(`${BASE}/auth/me`, { credentials: 'same-origin' });
    if (!res.ok) return { authenticated: false };
    return await res.json();
  } catch {
    return { authenticated: false };
  }
}

export async function fetchLogout() {
  try {
    await fetch(`${BASE}/auth/logout`, { method: 'POST', credentials: 'same-origin' });
  } catch {
    /* 忽略 */
  }
}
