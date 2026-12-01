import type { RouteMeta } from 'vue-router';
import type { RouteKey } from '@elegant-router/types';
import ElegantVueRouter from '@elegant-router/vue/vite';

export function setupElegantRouter() {
  return ElegantVueRouter({
    layouts: {
      base: 'src/layouts/base-layout/index.vue',
      blank: 'src/layouts/blank-layout/index.vue'
    },
    routePathTransformer(routeName, routePath) {
      const key = routeName as RouteKey;

      if (key === 'login') {
        const modules: UnionKey.LoginModule[] = ['pwd-login', 'code-login', 'register', 'reset-pwd', 'bind-wechat'];

        const moduleReg = modules.join('|');

        return `/login/:module(${moduleReg})?`;
      }

      return routePath;
    },
    onRouteMetaGen(routeName) {
      const key = routeName as RouteKey;

      const constantRoutes: RouteKey[] = ['login', '403', '404', '500'];

      const icons: Record<string, string> = {
        overview: "mdi:view-dashboard-outline",
        seaside: "mdi:waves",
        live: "mdi:flash-outline",
        events: "mdi:format-list-bulleted",
        deliveries: "mdi:send-check-outline",
        send: "mdi:email-fast-outline",
        audit: "mdi:clipboard-text-clock-outline",
        config: "mdi:cog-outline"
      };
      const orders: Record<string, number> = {
        overview: 1, seaside: 2, live: 3, events: 4, deliveries: 5, send: 6, audit: 7, config: 8
      };

      const meta: Partial<RouteMeta> = {
        title: key,
        i18nKey: `route.${key}` as App.I18n.I18nKey,
        icon: icons[key],
        order: orders[key]
      };

      if (constantRoutes.includes(key)) {
        meta.constant = true;
      }

      return meta;
    }
  });
}
