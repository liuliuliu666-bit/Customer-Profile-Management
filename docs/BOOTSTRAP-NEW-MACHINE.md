# 新电脑从 GitHub 启动

交接只提供 GitHub 仓库。原负责人电脑、`.local`、真实数据库、原件、历史密钥和本机浏览器配置都不随仓库传输。

## 1. 准备

安装 Git、Node.js 24、Python 3.10、Google Chrome 和 pnpm。Windows 使用普通 PowerShell，Linux 安装 Xvfb。

克隆：

```powershell
git clone https://github.com/liuliuliu666-bit/Customer-Profile-Management.git bond-address-hardening
cd bond-address-hardening
git checkout main
git status --short --branch
```

先读 `AGENTS.md`、`HANDOFF.md`、`docs/PROJECT-HANDOFF-20261201.md`。如果交接时存在 WIP 快照，按交接书恢复。

## 2. 依赖

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
pnpm install --frozen-lockfile --ignore-scripts
```

Linux 将解释器路径换成 `.venv/bin/python`，并安装 Chromium 运行依赖和 `xvfb`。

## 3. 本机配置

创建 `.local`，复制 `config-examples` 下的模板并填写：

- `.local/qwen.env`：从法务或供应商重新取得 Key。
- `.local/smarty.env`：Smarty Auth ID 和 Token。
- 可选 `BOND_BROWSER_PROXY`，默认直连。

密钥格式参考现有 `README.md`，不要提交 `.local`。

## 4. 首次启动和超级管理员

先运行：

```powershell
pnpm local:recognition
```

首次终端会要求给 `local-review` 设置密码。启动后用该账号登录。

创建或使用另一个普通账号，再执行：

```powershell
.\.venv\Scripts\python.exe scripts\promote_superadmin.py `
  --root .local\recognition --username 新老板账号
```

重新登录确认仪表盘、账号管理和审计可见。

## 5. 空库体验

仓库不包含原负责人真实数据。需要演示数据时：

```powershell
.\.venv\Scripts\python.exe -B -m backend.tests.generate_recognition_fixtures .local\recognition-fixtures
```

权限账号和档案使用 `scripts/seed_permission_acceptance.py --root .local/permission-acceptance`，然后以 `--acceptance` 启动独立 5184。

## 6. 验证

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend\tests
cd frontend
node --experimental-strip-types --test tests\*.test.mjs
node node_modules\vue-tsc\bin\vue-tsc.js --noEmit
```

浏览器登录、上传一份合成材料、打开档案并检查图片接口。地址测试需要有效 Smarty/Qwen 配置，挑战时按接管流程处理。

## 7. 真实数据

本交接未提供数据库和原件。若业务后续单独交付历史数据，至少提供 `cases.sqlite3` 与 `originals/`，按 `deployment-storage-handoff.md` 核对摘要和 integrity。只有数据库没有原件无法恢复材料包。

## 8. 常见问题

- Chrome 启动失败：检查 Chrome 路径或 `BOND_CHROME_BIN`。
- 图片解码失败：使用非沙箱普通进程启动。
- Origin 403：使用实际同源地址，检查 `BOND_FRONTEND_ORIGIN(S)`。
- Smarty 判 VPN：使用直连出口。
- 本地 8 GB 507：清理旧测试库或提高 `BOND_STORAGE_LIMIT_GB`。
