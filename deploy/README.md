# BOND 生产部署模板

模板对应 Linux systemd 与 Nginx。Windows 仍可使用
`install-address-evidence-worker-nssm.ps1`，再把
`scripts/check-address-evidence-health.ps1` 接到计划任务。

## 首次引导

1. 复制 `api.env.example` 到 `/etc/bond/api.env`，复制 `secrets.env.example`
   到 `/etc/bond/secrets.env`。两份文件设为 `root:bond 0640`。
2. 空环境先执行一次 `scripts/bootstrap_superadmin.py` 创建初始超级管理员，
   密码从权限为 `0600` 的临时文件读取。删除临时密码文件后，将
   `BOND_INITIAL_SUPERADMIN_USERNAME` 指向该账号。API 每次启动执行
   `scripts/promote_superadmin.py`，已是 superadmin 时幂等退出。
3. 设置 `BOND_ENV=production`、`BOND_COOKIE_SECURE=1`，只通过 HTTPS 暴露入口。
   生产 Origin 只接受 `BOND_FRONTEND_ORIGIN` 或逗号分隔的 `BOND_FRONTEND_ORIGINS`；
   本地服务额外接受同端口 `127.0.0.1` 与 `localhost`。
4. 安装 `bond-api.service`、`bond-address-evidence-worker.service`，两者都配置自动重启。
   Worker 使用 `xvfb-run` 提供可见渲染表面；Linux 主机需预装 `xvfb` 与 Chrome。
5. 安装 `bond-health-alert.service` 和 `.timer`，在 `/etc/bond/health.env` 配告警 webhook。
6. Nginx 使用 `nginx-bond-tls.conf` 直接提供 `frontend/dist`，并把 `/api/`
   代理到 `127.0.0.1:8871`；不得再把生产入口代理到本机 Vite 的 5183。
   Nginx 覆盖 `X-Forwarded-For`，API 才能审计真实客户端 IP。
   `BOND_TRUSTED_PROXIES` 只填写实际反向代理地址或网段；未命中代理时忽略该请求头。
   Windows 5183/5184 由 `scripts/serve-production.mjs` 提供同一生产 `dist` 契约：
   静态资源带不可变缓存，页面路由回退到 `index.html`，`/api/` 代理到各自回环 API。

## 程序、数据和发布目录

- 程序：`/srv/bond/releases/<commit>/`，`/srv/bond/current` 指向当前发布。
- 持久数据：`/srv/bond-data/`。
- 秘密配置：`/etc/bond/`，仅 `root:bond` 可读。
- 日志：`/var/log/bond/`，使用 `logrotate-bond.conf`。

API、Worker 和备份恢复脚本都使用同一个 `BOND_LOCAL_ROOT`。发布切换只改
`/srv/bond/current` 符号链接；回滚只把链接切回上一已验证发布。

## 发布和恢复工具

```bash
/srv/bond/current/.venv/bin/python deploy/release_tools.py build \
  --root /path/to/clean/checkout --output /srv/bond/releases

/srv/bond/current/.venv/bin/python deploy/release_tools.py backup \
  --source-root /srv/bond-data --destination /backup/bond-YYYYMMDD-HHMM \
  --profile /srv/bond-data/browser-profile \
  --browser-temp /srv/bond-data/browser-temp \
  --config /etc/bond/secrets.env

/srv/bond/current/.venv/bin/python deploy/release_tools.py verify \
  --backup /backup/bond-YYYYMMDD-HHMM

/srv/bond/current/.venv/bin/python deploy/release_tools.py restore \
  --backup /backup/bond-YYYYMMDD-HHMM \
  --destination /srv/bond-restore-drill
```

`build` 以 Git 提交生成不可变 tar.gz、`release-manifest.json` 和
`SHA256SUMS`。`backup` 使用 SQLite backup API，拒绝任何数据库文档在
`originals/` 中缺失或摘要不一致的备份。`restore` 默认要求目标为空目录。
回滚构建必须用 `--commit <完整提交>` 从 Git 对象取源码；若旧前端 `dist`
已被单独保全，再用 `--frontend-dist <目录>` 指定该构建。manifest 的
`git_commit`、`rollback_commit`、前端资源名和 schema 必须与包内容一致。

## 反向代理和 Cookie

生产必须由 Nginx 终止 TLS。Cookie 使用 `HttpOnly`、`SameSite=Lax` 和 `Secure`；
CSRF Cookie 可由前端读取，但写请求仍要同时带请求头。前后端必须同源，不能让浏览器
直接跨域访问 8871。

登录入口默认 60 秒窗口内限制单 IP 60 次、单用户名 10 次。可在 `api.env` 调整
`BOND_LOGIN_WINDOW_SECONDS`、`BOND_LOGIN_IP_LIMIT`、`BOND_LOGIN_USER_LIMIT`；
入口窗口重启即清空，账号连续失败锁定仍保留在数据库。

## Worker 守护

Worker 通过 systemd `Restart=always` 或 NSSM `AppExit Default Restart` 拉起。
健康探针同时检查 Worker 心跳和匿名 API 返回 401；Webhook 只在健康时发送成功回执，
失败时由 systemd/监控平台告警。服务端接管 Challenge 仍需要 SSH 转发调试端口或服务器
桌面，首轮部署要单独验证出口网络。
Chrome 调试端口固定绑定 `127.0.0.1`，只通过 SSH 回环转发使用，不加入公网监听。
Google 街景当前在纯 headless 下可能只返回空画布，因此 Worker 固定设置
`BOND_BROWSER_HEADLESS=0`，在 Xvfb 或 Windows 后台桌面中运行。Worker 启动时会
拒绝 `BOND_BROWSER_HEADLESS=1`、Linux 无 `DISPLAY` 或缺少 Chrome，不静默降级。
健康探针检查 Worker 心跳、Chrome 版本、浏览器状态、两个目录可写和匿名 API 401。
受控切换可设置 `BOND_ADDRESS_WORKER_MAINTENANCE=1`，让 Worker 启动 Chrome 和心跳
但不认领队列。移除变量并重启 Worker 后才会恢复正常调度；切换窗口内必须保持该模式，
避免改写 queued、paused、needs_login 和 cancelled 项。

## 地址适配保护

`/etc/bond/address-evidence.env` 可配置 `BOND_OC_MIN_INTERVAL`、
`BOND_OC_FAILURE_THRESHOLD`、`BOND_OC_COOLDOWN_SECONDS` 和
`BOND_SMARTY_CURL_FALLBACK`。默认 1.5 秒节流、连续 3 次失败熔断 120 秒，并允许
Smarty 在 urllib 连接失败时使用系统 `curl`。

## 本地验证边界

Windows 开发机可以验证 Python 工具、备份恢复、迁移、HTTP 权限和静态模板一致性；
systemd、Xvfb、Nginx TLS、Chrome 的 Linux 可见渲染和防火墙必须在目标服务器执行
`deploy/server_preflight.py --host` 及浏览器联调。没有目标服务器时不宣称生产部署完成。
