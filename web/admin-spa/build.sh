#!/bin/bash
# 从官方 Soybean Admin 构建「海边控制台」。
# 用法：./build.sh [工作目录]     默认 /tmp/soybean-admin
# 产物：<工作目录>/dist，拷到 /opt/qqbot-core/web/spa/ 即生效。
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${1:-/tmp/soybean-admin}

if [ ! -d "$SRC/.git" ]; then
  echo "==> 克隆 soybean-admin"
  git clone --depth 1 https://github.com/soybeanjs/soybean-admin.git "$SRC"
fi

echo "==> 清掉演示首页，盖上海边的源码"
rm -rf "$SRC/src/views/home"
cp -r "$HERE/overlay/." "$SRC/"

echo "==> 改配置与文案"
node "$HERE/setup.mjs" "$SRC"

cd "$SRC"
export PATH=/opt/node22/bin:$PATH
command -v pnpm >/dev/null || npm i -g pnpm --registry=https://registry.npmmirror.com

if [ ! -d node_modules ]; then
  echo "==> 装依赖"
  pnpm i --registry=https://registry.npmmirror.com
fi

echo "==> 生成路由并构建"
pnpm gen-route || true
pnpm build

echo "==> 完成：$SRC/dist"
echo "部署：rsync -a --delete $SRC/dist/ /opt/qqbot-core/web/spa/ && systemctl restart qqbot"
