# 部署存储与浏览器交接

## 浏览器可见性

生产 Worker 使用 Xvfb 虚拟屏，设置 `BOND_BROWSER_HEADLESS=0`，让 Chrome 保有可见渲染表面；用户电脑不会出现 Chrome。

Google 当前在纯 headless 下会返回空街景画布，因此正常采集也必须留在虚拟屏中运行。
OpenCorporates 验证或登录失效时，用户网页显示需要接管；管理员通过 SSH 转发 9223
端口或服务器桌面处理，然后点击继续。普通用户不安装 Chrome，也不需要登录外部站点。

## 固定存储位置

所有持久数据放在 `/srv/bond-data`，不放在程序目录：

- SQLite：`/srv/bond-data/cases.sqlite3`
- 原件和截图：`/srv/bond-data/originals/`
- 上传会话与分片：`/srv/bond-data/upload-batches/`
- 分拣批次：`/srv/bond-data/sorting/`
- 浏览器配置：`/srv/bond-data/browser-profile/`
- 临时文件：`/srv/bond-data/browser-temp/`
- 挑战截图与诊断：`/srv/bond-data/address-evidence-challenges/`
- 密钥环境文件：`/etc/bond/secrets.env`，不属于数据根但必须纳入加密备份

数据库中的 `documents.path` 只保存随机文件名，完整文件固定在 `originals` 下。图片接口要求登录并按档案归属校验。

## 初始化

```bash
sudo install -d -o bond -g bond -m 750 /srv/bond-data
sudo install -d -o bond -g bond -m 750 \
  /srv/bond-data/originals /srv/bond-data/browser-profile \
  /srv/bond-data/browser-temp /srv/bond-data/address-evidence-challenges \
  /srv/bond-data/upload-batches /srv/bond-data/sorting
sudo install -d -o bond -g bond -m 750 /var/log/bond
sudo install -d -o root -g bond -m 750 /etc/bond
```

API 和 Worker 均设置 `BOND_LOCAL_ROOT=/srv/bond-data`。浏览器临时目录与 profile 不得交给 `PrivateTmp` 的随机目录长期保存。

Windows/NSSM 安装 Worker 时用 `-DataRoot D:\bond-data` 指定同一持久目录，安装脚本会创建 profile/temp 并写入统一环境。

本地开发默认上限为 8 GB，达到后 API 返回 507 并停止新上传/证据写入，不自动删除原件。服务器在 API 和 Worker 环境分别设置相同的 `BOND_STORAGE_LIMIT_GB`；模板默认 100 GB，按磁盘容量调整。

## 备份

备份必须同时包含数据库和原件：

```text
/srv/bond-data/cases.sqlite3
/srv/bond-data/originals/
```

使用 `deploy/release_tools.py backup`。它通过 SQLite backup API 生成一致性数据库快照，
复制原件、上传/分拣状态、挑战截图、浏览器 profile 和显式指定的配置，再逐份按数据库
摘要校验原件。`release_tools.py verify` 重算所有文件摘要。正式切换或恢复前停止 API 和
Worker，保证 profile 不是热复制。恢复时同时恢复数据库与原件，禁止割裂恢复。

## 保留与容量

原件至少保留到材料包交付后 90 天，实际期限按业务政策。磁盘低于 15% 告警并暂停新采集，低于 8% 暂停上传。日志与浏览器临时文件单独轮转，不得清理 originals。

## 服务器检查

- API `127.0.0.1:8871` 只允许本机 Nginx 访问，8872 只用于隔离验收。
- Chrome 调试口 9223 仅绑回环，管理员用 SSH 转发。
- Worker 设置在 Xvfb 下运行并固定 `BOND_BROWSER_HEADLESS=0`；缺少 Xvfb 时应启动失败，不自动降级为街景空画布模式。
- `/srv/bond-data` 只允许 `bond` 服务和部署管理员访问。

## OpenCorporates 网页接管

Linux 生产环境优先从 BOND 的“打开验证窗口”接管对应标签页，
详见 [在线人工验证](address-evidence.md#opencorporates-在线人工验证)。
API 与采集服务须使用相同的数据根目录和系统账号。画面经 BOND 的 HTTPS 返回。
无需对外开放 Chrome 调试端口。固定的 Chrome 配置目录沿用站点允许保留的登录状态。
