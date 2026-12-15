# 上线门禁与回滚

本流程以冻结备份为边界。演练备份的数据库、原件清单和证据清单 SHA-256 分别为
`B4E707D5...77F00D`、`44FB8C57...C9951`、`39EC528C...3D0E`，完整性为 `ok`。
真实恢复演练耗时 7.174 秒，恢复后摘要和行数一致。

## 发布门禁

以下任一项失败都保持旧 API/Worker/判定不切换：

- 数据库迁移双跑行数变化、integrity 非 `ok` 或恢复摘要不一致。
- HTTPS、可信代理、Secure Cookie、CSRF 或四角色隔离失败。
- Worker 受控退出后超过 3 秒未恢复，或队列/API 中断。
- 接管令牌可复用，或恢复后重做已完成证据。
- 三档地址门禁、20 档真实双跑差异非零。
- 后端、前端、类型检查、构建或差异检查失败。

## API 回滚

1. 从 Nginx 临时返回维护页，或停止 `bond-api.service`。
2. 将 `/srv/bond` 切回上一个已验证发布目录/提交，不执行原地强制重置。
3. 恢复上一版 `/etc/bond/api.env`，保留 `BOND_ENV=production` 和正确代理网段。
4. 启动 API，检查 `/api/address-evidence/health`、匿名 `/api/auth/me` 返回 401、
   登录、档案列表和审计。`/api/local-recognition/health` 只用于启动器握手，不是
   生产健康入口。
5. API 未通过健康检查时继续由 Nginx 维护页承接，不放开工位入口。

## Worker 回滚

1. 停止 `bond-address-evidence-worker.service`，保留数据库中的队列、暂停和等待接管状态。
2. 切回上一发布目录，恢复上一版 `address-evidence.env`。
3. 在 Xvfb 下启动 Worker，确认健康接口 `healthy=true`、两个目录探针均为 `writable`。手动测试任务启动 Chrome 后确认 9223 只监听 `127.0.0.1`，空闲后确认端口退出。
4. 先恢复一个排队项，确认只续跑未完成证据，再恢复全队列。

## 数据库和证据目录

1. 停止 API、识别 Worker 和地址 Worker，禁止新写入。
2. 对当前故障态另存数据库、`originals/`、`upload-batches/`、`sorting/`、
   `address-evidence-challenges/`、浏览器 profile 和必要配置，保留现场。
3. 恢复冻结的 `cases.sqlite3` 和 `originals/`；证据目录按同一冻结清单恢复。
4. 执行 `deploy/release_tools.py verify` 和 `PRAGMA integrity_check`，核对账号、档案、原件、地址版本、分拣批次、
   人工类型、字段行数以及原件/证据清单 SHA-256。
5. 校验通过后先启动 API，再启动 Worker；校验失败保持入口维护状态。

## Cookie 和 TLS

正常回滚保持 Secure Cookie。只有 Nginx TLS 整体不可用且临时降级为内网 HTTP 时，
才同时设置 `BOND_COOKIE_SECURE=0`、`BOND_ENV=production` 以外的明确临时值，并
把 `BOND_FRONTEND_ORIGIN` 改为实际 HTTP 同源地址。TLS 恢复后必须重新启用 Secure
Cookie并重新登录。

## 验收记录

权限、HTTPS、地址三档、20 档双跑、Worker 恢复、仪表盘截图、迁移双跑和恢复摘要
保存在本机 `.local/launch-gate/`。生产发布前由操作人复述备份位置、恢复耗时和
维护页开关，再执行切换。

## 2026-12-04 5183 当前回滚点

- 当前 5183 release：`d3f4d537569e78e4a8d5c025f5efbc2a9d4a0262`，
  包 SHA-256
  `176ac945c236d9bf9934cb12b45fb0689531bac4bd0e4b2b78545cf9c3c58b42`。
- 回滚源码：`cc04b9dd45052a05349542943d798cf0b534552c`（schema 0）加现场精确
  `index-BegwiQWL.js`。
- 回滚包 SHA-256：
  `99ac292b178c64b47392ebed8a01f0cee635e918f62177455e1f66d01796bd07`。
- 切换前冷备份位于
  `.local/switch-8336bfa-20261204T1940/pre-switch-backup`，数据库摘要
  `bc1a12f00b01a7113ad69f503c3e52950e155aaf3b20fcbeb080114ae8bda050`，
  integrity `ok`，7,569 份原件匹配。
- Worker 当前为 maintenance 模式。回滚不得自动恢复正常采集，恢复队列仍需单独授权。
