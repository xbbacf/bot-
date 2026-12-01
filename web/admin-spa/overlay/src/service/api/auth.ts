import { fetchLoginPassword, fetchMe } from '../qqbot-auth';

/**
 * 登录：后端只认密码（admin 端没有用户名），登录态走同源 cookie。
 * 为了复用框架的 auth store，这里把结果包装成它期望的 {data, error} 结构。
 */
export async function fetchLogin(_userName: string, password: string) {
  const r = await fetchLoginPassword(password);
  if (!r.ok) {
    return { data: null as any, error: new Error(r.message) };
  }
  return { data: { token: 'cookie-session', refreshToken: 'cookie-session' } as any, error: null };
}

/** 取当前登录信息，映射成框架的用户信息结构 */
export async function fetchGetUserInfo() {
  const me = await fetchMe();
  if (!me.authenticated) {
    return { data: null as any, error: new Error('未登录') };
  }
  return {
    data: {
      userId: 'admin',
      userName: '管理员',
      roles: ['R_SUPER'],
      buttons: []
    } as any,
    error: null
  };
}

/** 后端没有 refresh token 机制 */
export async function fetchRefreshToken(_refreshToken: string) {
  return { data: null as any, error: new Error('不支持刷新 token') };
}

export async function fetchCustomBackendError(code: string, msg: string) {
  return { data: { code, msg }, error: null };
}
