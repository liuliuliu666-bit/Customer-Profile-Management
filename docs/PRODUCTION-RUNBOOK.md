# BOND 生产服务器部署 Runbook

## 独立部署 bond-profile 的前端验收

仅当 `bond-profile-web` 将 `/srv/bond-profile/current/frontend/dist` 绑定到
`/srv/www` 时适用。发布和回滚切换 `current` 后，执行 `docker restart bond-profile-web`
使挂载跟随新目录。核对容器内 `/srv/www/index.html`、当前发布包入口与站点实际返回的
`/address-reviews` 的 SHA-256 一致，并核对页面依赖的 AddressReview 脚本可下载且摘要一致。
只检查宿主机链接和 API 健康状态无法发现旧挂载。以下为通用部署参考。

> 状态：服务器尚未购买，本文件是采购和授权后执行的生产操作稿。
>
> 未在 Linux 真机执行前，不得标记“生产联调完成”。

## 零、部署参数闸门

以下值尚未由基础设施或业务提供。不得使用示例域名、示例证书、临时目录或个人账号启动生产。

| 参数 | 当前状态 | 启动前置 |
| --- | --- | --- |
| 操作系统与版本 | 未提供 | 必须与已验收的 Linux 依赖一致 |
| CPU / 内存 / 磁盘 | 未提供 | 按原库、profile、日志和 90 天备份保留核算 |
| IP / DNS | 未提供 | A/AAAA 与 TLS 域名解析完成 |
| SSH 入口与部署账号 | 未提供 | 限额访问、禁用共享密码、确认 sudo |
| 维护窗口 | 未提供 | 业务、开发、运维和回滚负责人同时在线 |
| TLS 证书与续期 | 未提供 | 证书链和私钥校验通过 |
| 备份目的地 | 未提供 | 容量、加密、保留期和恢复权限已确认 |
| Chrome 出口 / 代理 | 未提供 | 三站可达且 Smarty 不判 VPN |
| 超级管理员验收账号 | 未提供 | 密码管理器创建，不写入文档 |
| 管理员验收账号 | 未提供 | 可复核普通用户范围 |
| 普通用户验收账号 | 未提供 | 两个账号用于互访 404 |
| 真实数据授权人 | 未提供 | 数据范围、时点和用途签认 |
| 正式回滚负责人 | 未提供 | 可执行维护页切换和数据恢复 |

参数未齐时只能继续本地/旁路演练，不能进入正式入口切换。

## 服务器到位前的交付清单

- 发布：固定源码提交和带 SHA-256 的不可变包，备齐上一版发布包、清单、依赖锁和迁移脚本。
- 配置：准备 API、地址 Worker、Nginx、systemd 和告警模板，分别列出本机与生产参数。密钥和浏览器会话留在授权主机。
- 备份：冻结写入后冷备数据库、原件、证据和挑战图，另存配置与必要的 Chrome profile，记录 schema、SQLite 完整性、行数和清单摘要。
- 恢复：在旁路按冻结清单还原数据库与文件，先验证摘要和版本，再启动 API 和维护 Worker。发布失败按[上线门禁与回滚](launch-gate-rollback.md)保留故障现场并切回。
- 服务器到位后的实测项包括生产域名和 TLS、登录 Cookie 和 CSRF、Chrome/Xvfb、真实外站出口和接管、生产权限隔离与备份恢复耗时。

## 一、责任与前置条件

| 事项 | 责任人 | 完成条件 |
| --- | --- | --- |
| 服务器、域名、DNS | 基础设施负责人 | 明确主机、IP、域名、维护窗口和访问控制 |
| TLS 证书 | 运维负责人 | 证书链有效，私钥权限正确 |
| Chrome/Xvfb 出口 | 基础设施与安全负责人 | 直连或批准代理可访问三站，9223 仅回环 |
| 源码和发布包 | 开发负责人 | Git 提交干净，测试通过，manifest 和摘要齐全 |
| 真实数据 | 业务负责人 | 授权范围、原件与数据库成套、迁移时点明确 |
| 正式切换 | 业务、开发、运维共同签认 | 维护窗口、备份、回滚负责人均在现场 |
| 全库补跑 | 业务负责人单独确认 | 预览范围、排除原因、请求量和恢复方案已确认 |

建议服务器基线：Ubuntu 22.04 LTS、4 vCPU、8 GB 内存、200 GB SSD，时区
`Asia/Shanghai`。容量是暂定建议，采购前按原件增长、浏览器 profile 和备份保留期确认。

## 二、目录和端口

| 用途 | 生产值 |
| --- | --- |
| 程序当前链接 | `/srv/bond/current` |
| 不可变发布 | `/srv/bond/releases/<commit>` |
| 持久数据 | `/srv/bond-data` |
| SQLite | `/srv/bond-data/cases.sqlite3` |
| 原件 | `/srv/bond-data/originals` |
| 浏览器 profile | `/srv/bond-data/browser-profile` |
| 浏览器临时目录 | `/srv/bond-data/browser-temp` |
| 挑战截图 | `/srv/bond-data/address-evidence-challenges` |
| 上传/分拣状态 | `/srv/bond-data/upload-batches`、`/srv/bond-data/sorting` |
| 配置 | `/etc/bond` |
| API | `127.0.0.1:8871` |
| Chrome debug | `127.0.0.1:9223` |
| HTTPS | `443/tcp` |

8872 只用于本机 5184 验收，9223 不得开放公网。生产浏览器只访问 443。

### 环境差异

| 环境 | 前端 / API | 数据 | 账号与 Cookie | Worker/Chrome |
| --- | --- | --- | --- | --- |
| 本地开发 | `5180` / 可配置回环 API | 开发配置指定 | 开发账号，本地 HTTP Cookie | 本地 Chrome，默认 visible |
| 5183 | `5183` / `8871` | `.local/recognition` | 本机授权账号，HTTP Cookie | 生产 `dist` 由同源静态服务提供，真实 Worker 独立运行 |
| 5184 | `5184` / `8872` | `.local/recognition-acceptance` | 合成验收账号，HTTP Cookie | 合成入口，不能计入正式业务 |
| 生产 | `/srv/bond/current/frontend/dist` / 回环 `8871` | `/srv/bond-data` | 正式账号，HTTPS Secure Cookie | systemd + Xvfb，profile 固定在数据根 |

## 三、安装系统依赖

1. 创建服务账号和目录：

   ```bash
   sudo useradd --system --home /srv/bond --shell /usr/sbin/nologin bond
   sudo install -d -o root -g root -m 755 /srv/bond /srv/bond/releases
   sudo install -d -o root -g bond -m 750 /etc/bond
   sudo install -d -o bond -g bond -m 750 /srv/bond-data /var/log/bond
   sudo install -d -o bond -g bond -m 750 \
     /srv/bond-data/originals /srv/bond-data/browser-profile \
     /srv/bond-data/browser-temp /srv/bond-data/address-evidence-challenges \
     /srv/bond-data/upload-batches /srv/bond-data/sorting
   ```

2. 安装软件包：

   ```bash
   sudo apt update
   sudo apt install -y python3.10 python3.10-venv python3-pip nginx xvfb \
     sqlite3 curl ca-certificates logrotate fonts-liberation
   ```

3. 安装 Google Chrome Stable，或设置 `BOND_CHROME_BIN` 指向已验证的 Chrome。
4. 启用时间同步：

   ```bash
   sudo timedatectl set-timezone Asia/Shanghai
   timedatectl status
   ```

5. 防火墙只开放受限 SSH、80 和 443。拒绝 8871、8872、9223。

## 四、构建并校验发布包

在干净构建机：

```bash
git status --short --branch
node frontend/node_modules/vite/bin/vite.js build --configLoader runner
python deploy/release_tools.py build \
  --root . --output /tmp/bond-releases \
  --rollback-commit 35cfeb5655362d56980d34aedf0f29186fbe13cd
sha256sum -c /tmp/bond-releases/bond-<commit>.tar.gz.sha256
tar -tzf /tmp/bond-releases/bond-<commit>.tar.gz >/tmp/bond-release-files.txt
```

发布包必须包含源码、`frontend/dist`、systemd/Nginx 模板、环境模板、
`release-manifest.json` 和 `SHA256SUMS`。

服务器安装：

```bash
release=/srv/bond/releases/<full-commit>
sudo install -d -o root -g root -m 0755 "$release"
sudo tar -xzf /tmp/bond-<commit>.tar.gz -C "$release" --strip-components=1
sudo python3.10 -m venv "$release/.venv"
sudo "$release/.venv/bin/pip" install -r "$release/backend/requirements.txt"
sudo "$release/.venv/bin/python" "$release/deploy/server_preflight.py" --root "$release"
sudo ln -sfn "$release" /srv/bond/current
```

安装后运行 `deploy/server_preflight.py --root /srv/bond/current --host`。任何项失败
都不得启动生产入口。

## 五、配置和初始账号

1. 复制环境模板：

   ```bash
   sudo install -o root -g bond -m 0640 deploy/api.env.example /etc/bond/api.env
   sudo install -o root -g bond -m 0640 \
     deploy/address-evidence.env.example /etc/bond/address-evidence.env
   sudo install -o root -g bond -m 0640 deploy/secrets.env.example /etc/bond/secrets.env
   sudo install -o root -g bond -m 0640 deploy/health.env.example /etc/bond/health.env
   ```

2. 填写真实域名、证书路径、代理网段、Smarty/Qwen 配置。密钥不得写入命令历史、
   聊天、日志或 Git。建议由密钥管理系统下发后直接写文件。
3. 校验权限：

   ```bash
   sudo chown root:bond /etc/bond/*.env
   sudo chmod 0640 /etc/bond/*.env
   sudo stat -c '%a %U:%G %n' /etc/bond/*.env
   ```

4. 空环境创建初始超级管理员：

   ```bash
   umask 077
   printf '%s\n' '由密码管理器生成的临时强密码' > /root/bond-initial-password
   /srv/bond/current/.venv/bin/python \
     /srv/bond/current/scripts/bootstrap_superadmin.py \
     --root /srv/bond-data --username bond-boss \
     --password-file /root/bond-initial-password
   shred -u /root/bond-initial-password
   ```

5. 将 `BOND_INITIAL_SUPERADMIN_USERNAME` 设为 `bond-boss`，后续每次 API 启动只会
   幂等确认该账号为 superadmin。

## 六、安装服务和 Nginx

1. 安装 systemd：

   ```bash
   sudo install -m 0644 deploy/bond-api.service /etc/systemd/system/
   sudo install -m 0644 deploy/bond-address-evidence-worker.service /etc/systemd/system/
   sudo install -m 0644 deploy/bond-health-alert.service /etc/systemd/system/
   sudo install -m 0644 deploy/bond-health-alert.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable bond-api.service bond-address-evidence-worker.service
   sudo systemctl enable --now bond-health-alert.timer
   ```

2. 安装日志轮转：

   ```bash
   sudo install -m 0644 deploy/logrotate-bond.conf /etc/logrotate.d/bond
   sudo logrotate --debug /etc/logrotate.d/bond
   ```

3. 安装 Nginx。将模板中的域名、证书和私钥替换为实际值：

   ```bash
   sudo install -m 0644 deploy/nginx-bond-tls.conf /etc/nginx/sites-available/bond
   sudo ln -sfn /etc/nginx/sites-available/bond /etc/nginx/sites-enabled/bond
   sudo nginx -t
   sudo systemctl reload nginx
   ```

4. 配置证书自动续期并验证续期后能 reload Nginx。

## 七、空环境验收

按顺序执行且全部通过后进入真实数据准备：

```bash
sudo systemctl start bond-api.service bond-address-evidence-worker.service
sudo systemctl status --no-pager bond-api.service bond-address-evidence-worker.service
curl -fsS http://127.0.0.1:8871/api/address-evidence/health
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8871/api/auth/me
/srv/bond/current/.venv/bin/python deploy/bond_health_alert.py
ss -lntp
```

期望：

- 匿名 `/api/auth/me` 为 401。
- 健康返回 `healthy=true`、Chrome 版本、两个目录探针 `writable`。
- 8871、9223 只在 127.0.0.1。
- HTTPS 登录 Cookie 带 `Secure`、`HttpOnly`、`SameSite=Lax`。
- 上传一份合成 PDF/TXT，字段定位、OCR 和原件预览通过。
- Worker 在 Xvfb 中能启动 Chrome；没有 DISPLAY 或 headless=1 时启动失败。

## 八、导入真实数据

1. 在旧环境停止新写入并创建备份：

   ```bash
   python deploy/release_tools.py backup \
     --source-root /srv/bond-data --destination /backup/bond-cutover \
     --profile /srv/bond-data/browser-profile \
     --browser-temp /srv/bond-data/browser-temp \
     --config /etc/bond/secrets.env
   python deploy/release_tools.py verify --backup /backup/bond-cutover
   ```

2. 记录切换前状态：运行任务、挑战、暂停批次、上传未终结项、证据版本、人工编辑。
3. 将备份包按批准渠道传到新服务器，重算 SHA-256。
4. 停止新服务器 API 和 Worker，运行：

   ```bash
   /srv/bond/current/.venv/bin/python deploy/release_tools.py verify \
     --backup /approved-transfer/bond-cutover
   /srv/bond/current/.venv/bin/python deploy/release_tools.py restore \
     --backup /approved-transfer/bond-cutover \
     --destination /srv/bond-data --replace
   ```

5. 启动 API 时让 `Store` 执行 schema 迁移。再次启动必须幂等。
6. 不调用 `resume_queued` 外部 Worker 模式：API 启动不得改变等待接管状态或取消活动项。

## 九、旁路抽样验收

在切正式入口前用独立域名、SSH 隧道或维护模式访问新版：

- `2026120102`：11 份原件摘要、字段来源、`#511/#512/#513/#515`。
- `#213/#1121`：仍 queued、attempts 0，不重复创建。
- `20261204125`：MO 注册号、注册代理人、EIN、邮箱来源与待核状态。
- 至少一个等待接管档、一个暂停批次和一个未终结上传批次。
- 普通用户账号互相不可见，管理员范围正确。
- 人工编辑在刷新和普通重跑后保留。

## 十、正式切换

维护窗口开始时，使用最终 release 中的只读采集工具保存可比较状态：

```bash
/srv/bond/current/.venv/bin/python deploy/cutover_state.py \
  --root /srv/bond-data \
  --output /var/lib/bond-cutover/pre-switch
```

JSON 包含 schema、任务状态、暂停/等待/取消计数、未终结上传批次、人工值指纹、
文档指纹和证据版本指纹，不包含字段值或 OCR 文本。切换后必须在同一数据根重复执行，
逐项比较任务、上传和指纹。

1. 维护窗口停止新上传、新采集和外部接管。
2. 冻结旧 API、识别 Worker、地址 Worker 和新 API/Worker。
3. 保存切换前数据库和原件备份，完成恢复演练。
4. 将 Nginx 入口切到已验收的新版发布，保持同源 HTTPS。
5. 启动 API，确认迁移、登录、列表、原件和审计。
6. 启动 Worker，确认心跳、Chrome、目录可写和 9223 回环。
7. 观察旧任务：queued 可继续，paused 仍暂停，needs_login 仍等待，人工值、证据和分片不丢失。
8. 不自动恢复暂停任务，不自动启动全库补跑。
9. 前端必须由生产 `dist` 提供。Windows 5183 使用
   `scripts/local-recognition.mjs` 调用的 `scripts/serve-production.mjs`；切换后确认
   首页、带哈希静态资源和 SPA 路由均可加载，且进程命令中不再出现 Vite preview。
10. 维护窗口启动 Worker 时设置 `BOND_ADDRESS_WORKER_MAINTENANCE=1`。该模式仍启动
    Chrome、心跳和目录探针，但不认领 queued 项。切换验收完成前不得移除，完成后由
    授权人单独重启 Worker 恢复正常调度。

先保存切换后状态：

```bash
/srv/bond/current/.venv/bin/python deploy/cutover_state.py \
  --root /srv/bond-data \
  --output /var/lib/bond-cutover/post-switch
```

比较两份 JSON 的 `schema_version`、`explicit_tasks`、`unfinished_upload_batches`、
`fingerprints` 和批次状态分布。任何非预期差异按回滚条件处理。

## 十一、恢复与回滚

回滚触发条件：

- API 或 Worker 无法启动，迁移不幂等，integrity 非 `ok`。
- 数据库行数、原件摘要、人工值、证据或上传状态不一致。
- 权限越界、匿名接口不是 401、Secure Cookie/CSRF/TLS 失败。
- Worker 无法健康，Chrome/Xvfb 不工作，9223 非回环。
- 证据图片无法读取或旧任务丢失。

回滚步骤：

1. Nginx 切维护页，停止新 API 和 Worker。
2. 保留故障数据库、原件、profile、日志和迁移输出。
3. 将 `/srv/bond/current` 切回上一已验证发布。
4. 使用切换前备份恢复数据库和全部持久目录。
5. 运行 `release_tools.py verify` 和 `PRAGMA integrity_check`。
6. 启动旧 API、识别 Worker 和地址 Worker，检查登录和健康。
7. 恢复被冻结的暂停状态；不得自动恢复真实采集。
8. 记录事故、数据摘要、恢复耗时和业务影响。

## 十二、切换后单独审批

全库补跑、字段批量回写和外部站点大规模采集必须另发审批，执行前提供：

- 预览范围、排除原因、预计批次和请求量。
- 站点并发、冷却、人工接管和失败恢复。
- 暂停、继续、取消、重启恢复以及不再重复已完成站点的证据。
- 数据备份和回滚负责人。

本次演练没有启动任何真实全库补跑。
