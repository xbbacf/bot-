// 构建前把 Soybean Admin 的配置改成海边控制台需要的形态。
// 用法：node setup.mjs /path/to/soybean-admin
import fs from 'node:fs';
import path from 'node:path';

const dir = process.argv[2];
if (!dir) {
  console.error('用法: node setup.mjs <soybean-admin 目录>');
  process.exit(1);
}

const envPath = path.join(dir, '.env');
let env = fs.readFileSync(envPath, 'utf8');
const setEnv = (key, value) => {
  const re = new RegExp(`^${key}=.*$`, 'm');
  env = re.test(env) ? env.replace(re, `${key}=${value}`) : `${env}\n${key}=${value}`;
};
setEnv('VITE_BASE_URL', '/admin/');
setEnv('VITE_ROUTE_HOME', 'overview');
setEnv('VITE_ROUTER_HISTORY_MODE', 'hash');
setEnv('VITE_APP_TITLE', '海边 · 控制台');
setEnv('VITE_AUTOMATICALLY_DETECT_UPDATE', 'N');
fs.writeFileSync(envPath, env);

const zhRoutes = {
  overview: '概览',
  seaside: '海边数据',
  live: '实时流',
  events: '事件',
  deliveries: '投递',
  send: '发消息',
  audit: '审计',
  config: '配置'
};
const enRoutes = {
  overview: 'Overview',
  seaside: 'Seaside',
  live: 'Live',
  events: 'Events',
  deliveries: 'Deliveries',
  send: 'Send',
  audit: 'Audit',
  config: 'Config'
};

const patchLocale = (file, routes, title) => {
  const p = path.join(dir, file);
  const data = JSON.parse(fs.readFileSync(p, 'utf8'));
  Object.assign(data.route, routes);
  data.system.title = title;
  fs.writeFileSync(p, JSON.stringify(data, null, 2));
};

patchLocale('src/locales/langs/zh-cn.json', zhRoutes, '海边 · 控制台');
patchLocale('src/locales/langs/en-us.json', enRoutes, 'Seaside Console');

// 页脚版权文案换成自己的
const footer = path.join(dir, 'src/layouts/modules/global-footer/index.vue');
if (fs.existsSync(footer)) {
  fs.writeFileSync(
    footer,
    fs.readFileSync(footer, 'utf8').replace('Copyright MIT © 2021 Soybean', '海边控制台 · 本地部署')
  );
}

console.log('配置已改好：base=/admin/，hash 路由，首页=overview');
