# 海边控制台（Soybean Admin）

线上地址：https://mmkjyxgs.xyz/admin/

控制台基于开源项目 [Soybean Admin](https://github.com/soybeanjs/soybean-admin)（MIT，Vue 3 + Vite + Naive UI）。
仓库里**不放**整个上游框架，只放我们改动的文件和构建脚本；构建时克隆官方仓库再覆盖上去。

## 目录

- `build.sh`：克隆 → 覆盖 → 改配置 → 构建，产出 `dist/`
- `setup.mjs`：改 `.env`（`/admin/` 基路径、hash 路由）和中文/英文菜单文案
- `overlay/`：我们自己的文件，原样覆盖到上游同名路径
  - `src/service/qqbot.ts`：控制台数据层（同源 cookie + fetch，直接调 `/admin/api/*`）
  - `src/service/qqbot-auth.ts`：登录、鉴权、登出
  - `src/service/api/auth.ts`：把上面两个包成框架 auth store 期望的形状
  - `src/views/_builtin/login/index.vue`：只要密码的登录页
  - `src/views/{overview,seaside,live,events,deliveries,send,audit,config}/index.vue`：8 个页面
  - `build/plugins/router.ts`：给路由配图标和菜单顺序

## 构建与部署

```bash
cd web/admin-spa
./build.sh                          # 需要 Node 20+、能访问 npm 镜像
rsync -a --delete /tmp/soybean-admin/dist/ /opt/qqbot-core/web/spa/
systemctl restart qqbot
```

`main.py` 里 `STATIC_DIR` 指向 `web/spa`，FastAPI 把 `/admin` 挂成静态目录；
接口仍然是 `/admin/api/*`，路由先于静态目录匹配，不会被 SPA 抢走。

## 说明

- 路由用 **hash 模式**（`/admin/#/events`），所以反代不需要为 SPA 做 history 回退。
- 登录态是同源 cookie，`/admin/api/auth/login` 只认 `ADMIN_PASSWORD`，没有用户名。
- 事件页默认打码，接口只有带 `reveal=1` 才返回完整 ID；页面上点 ID 切换显示。
- 旧的纯静态控制台源码还留在 `web/static/`，保留作参考和回退。
