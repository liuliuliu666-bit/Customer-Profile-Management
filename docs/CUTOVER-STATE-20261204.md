# 2026-12-04 切换前真实状态清单

本文件记录只读采样，不包含业务字段、OCR 原文、密钥或人员信息。完整机器可读清单和
一致性 SQLite 快照保存在本机：

- `.local/cutover-state/5183-current-v2/cutover-state-20261204T092839Z.json`
- `.local/cutover-state/5183-current-v2/cases-20261204T092839Z.sqlite3`
- SQLite 快照 SHA-256：`0ffd136cfaa37f5f2b30126c31c28ed049a8fcf3125f6103642a6e19438c7e76`

## 运行环境

| 项目 | 当前值 |
| --- | --- |
| 5183 前端 | `index-BegwiQWL.js` |
| 5183 API | 回环 `8871` |
| 5183 数据库 | schema 0 |
| 5184 | 独立隔离环境，Worker idle，不计入真实业务 |
| 地址 Worker | `needs_login`，Chrome running |
| 队列项采样 | executable 4、paused 456、waiting_takeover 28 |
| 最近挑战 | `20261202121` OpenCorporates 公司 |

## 数据与任务

| 项目 | 数量/状态 |
| --- | --- |
| 账户 | 74 |
| 档案 | 723 |
| 文档 | 7,569 |
| 识别任务 | 813，全部 succeeded |
| 地址批次 | 214 |
| 地址任务项 | 1,122 |
| 地址证据版本 | 1,157 |
| 挑战记录 | 23 |
| 审计记录 | 7,810 |

地址批次：

- succeeded 151
- cancelled 28
- needs_login 30
- queued 4
- paused 1

地址任务项：

- queued 488
- running 2
- needs_review 86
- failed 156
- cancelled 321
- succeeded 69

明确保留：

- 批次 `#213`：queued，1 档，completed 0。
- 任务 `#1121`：`20261204137`，queued，attempts 0，无 lease。
- 复核期间出现新批次 `#214`：owner 10，manual，queued，1 档。
- 任务 `#1122`：`2026120497`，queued，attempts 0，无 lease。
- 其余 queued 批次为 `#210`、`#212`。
- 切换计划不得重新创建 `#213`。

`#214/#1122` 出现于 2026-12-04 17:24:38（北京时间），审计记录
`address.collect` 来源为回环超级管理员。本次部署准备没有调用该采集接口，未取消或改写
该任务；切换前需由当前操作人确认它是否属于预期业务操作。

## 未终结上传

| 批次 | 状态 | 文件 | pending | uploaded |
| --- | --- | ---: | ---: | ---: |
| 较早未终结批次 | expired | 33 | 33 | 0 |
| 当前未终结批次 | uploading | 413 | 130 | 8 |

合计 171 个文件为 pending 或 uploaded。正式切换前必须保持批次、分片和原始上传目录成套，
不得因数据库迁移丢失续传入口。

## 一致性指纹

| 数据集 | 行数 | SHA-256 |
| --- | ---: | --- |
| 人工编辑 | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` |
| 文档身份 | 7,569 | `73c5330917bb3f0e6764d3b3adfb55ba11437b7354cdb0809aa0317385dbf4c1` |
| 证据版本身份 | 1,157 | `9a96df31cdae2757f15d596856c631dca40f72328b88eaa8b9cd169dc036478d` |

指纹由非敏感标识字段规范化后计算。人工编辑内容只入指纹，不进入本文档。

## 使用方式

服务器切换窗口内使用同一工具：

```bash
python deploy/cutover_state.py --root "$BOND_DATA_ROOT" --output /var/lib/bond-cutover/pre
python deploy/cutover_state.py --root "$BOND_DATA_ROOT" --output /var/lib/bond-cutover/post
```

前后清单的任务、上传、证据指纹应一致。schema 是允许且预期从 0 变为 1 的字段。
