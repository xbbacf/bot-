/**
 * 海边控制台的数据层。
 * 直接用同源 cookie 鉴权的 fetch，不经过框架自带的 axios 封装：
 * 后端接口返回的是原始 JSON，没有 {code,data,msg} 包装。
 */
const BASE = '/admin/api';

export class ApiError extends Error {
  status: number;

  constructor(message: string, status = 0) {
    super(message);
    this.status = status;
  }
}

async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json', ...(init.headers as any) };
  const res = await fetch(BASE + path, { credentials: 'same-origin', ...init, headers });

  if (res.status === 401) {
    window.location.hash = '#/login';
    throw new ApiError('登录已过期，请重新登录', 401);
  }

  let body: any = {};
  try {
    body = await res.json();
  } catch {
    body = {};
  }

  if (!res.ok) {
    throw new ApiError(body?.detail || `请求失败（HTTP ${res.status}）`, res.status);
  }

  return body as T;
}

export function mask(id?: string) {
  if (!id) return '—';
  return '********' + id.slice(-4);
}

export function hhmmss(ts?: number) {
  if (!ts) return '—';
  return new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false });
}

export function stamp(ts?: number) {
  if (!ts) return '—';
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false });
}

export const qb = {
  me: () => api<any>('/auth/me'),
  overview: () => api<any>('/overview'),
  features: () => api<any>('/features'),
  seaside: () => api<any>('/seaside'),
  events: (limit = 100, type = '') =>
    api<any>(`/events?reveal=1&limit=${limit}${type ? `&type=${encodeURIComponent(type)}` : ''}`),
  deliveries: (unknownOnly = false) =>
    api<any>(`/deliveries?reveal=1&limit=100${unknownOnly ? '&unknown=true' : ''}`),
  audit: () => api<any>('/audit?limit=100'),
  config: () => api<any>('/config'),
  send: (payload: Record<string, any>) =>
    api<any>('/messages', { method: 'POST', body: JSON.stringify(payload) }),
  logout: () => api<any>('/auth/logout', { method: 'POST' }),
  stream: () => new EventSource(`${BASE}/stream`)
};
