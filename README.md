# 会员空间平台 · 合同电子签事件留痕与合同文件版本列表

工单 **S2-CRM-047**（Stage ii 数据与权限底座 / 模块：CRM 核心对象）。把合同接入企业通用变更历史：注册跟踪字段、电子签回调写入点、文件版本与历史两个查询接口、pytest 用例。

- 后端：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / Pydantic v2
- 数据库：生产 PostgreSQL 16，本仓库的迁移与测试用同一条 Alembic 迁移在 SQLite 上跑通（类型均为可移植类型，CI 无外部依赖）
- 数据：全部为虚构数据；代码与文档不出现客户名称；无任何向境外发送数据的第三方 SDK

---

## 一、快速开始

```bash
# 1. 依赖（Python 3.11+）
python -m pip install -r requirements.txt

# 2. 配置：只从环境变量读取（见 .env.example）
#    Linux/macOS: export  |  Windows PowerShell: $env:
$env:CRM_DATABASE_URL = "sqlite+pysqlite:///./crm_local.db"
$env:CRM_ESIGN_SERVICE_TOKEN = "local-dev-token"   # 可选，电子签回调的服务间令牌

# 3. 建表（Alembic 三步：upgrade -> downgrade -> upgrade 均可重入）
python -m alembic upgrade head
python -m alembic current          # 0001_contract_change_log (head)
python -m alembic check            # No new upgrade operations detected.

# 4. 测试（pytest 会用同一条迁移建库，等价于二次验证迁移可用）
python -m pytest -q

# 5. 起服务
python -m uvicorn app.main:app --host 127.0.0.1 --port 8123

# 6. 端到端 HTTP 演示（对着上面这个进程，输出见 evidence/http-demo.log）
python scripts/http_demo.py http://127.0.0.1:8123
```

迁移三步的可复制命令与 rc 记录在 [`evidence/migration-three-steps.log`](evidence/migration-three-steps.log)；pytest 原始输出在 [`evidence/pytest.log`](evidence/pytest.log)；真实 HTTP 会话在 [`evidence/http-demo.log`](evidence/http-demo.log)。

---

## 二、目录结构

```
app/
  main.py        FastAPI 工厂：request-id 中间件 + 统一错误信封 + 路由注册
  config.py      只从环境变量读取的配置（含 BIGINT 上限常量）
  db.py          engine / Session 工厂（懒加载，便于测试改 URL）
  deps.py        数据范围（X-Org-Id）与权限码依赖，全部失败关闭
  errors.py      统一 JSON 错误信封（400/403/404/405/409/422/500 同构）
  models.py      crm_contract、crm_change_log
  fields.py      跟踪字段注册表 + 快照/差分 + UTC(Z) 序列化
  history.py     record_change 桩、游标分页、历史行序列化
  esign.py       电子签事件判定与写入（幂等 + 乱序忽略）
  service.py     合同加载/序列化、日期窗口校验、文件版本推导
  routers/       contracts.py（CRUD/终止/历史/文件版本）、esign.py、meta.py
migrations/      Alembic env + 0001 初始迁移（两表 + 索引 + 唯一约束）
tests/           pytest：验收三项 + 分页 + 加固 + record_change 契约
scripts/         http_demo.py（真实 HTTP 端到端演示）
evidence/        pytest 原始日志、迁移三步 rc、HTTP 演示记录
```

---

## 三、字段注册（跟踪范围）

`app/fields.py::TRACKED_FIELDS` 是唯一事实来源，共 15 个字段：

```
contract_no, amount_fen, party_a_name, party_a_uscc, party_b_name, party_b_uscc,
sign_date, start_date, end_date, status, esign_status, esign_flow_id, file_key,
terminated_at, terminate_reason
```

- 金额一律 `amount_fen` 整数（分），上限 `9_223_372_036_854_775_807`（BIGINT），超限是 422 而不是 500。
- 日期字段按 `YYYY-MM-DD` 序列化；时间戳一律 UTC 且以 `Z` 结尾（`2026-12-13T15:30:02.453762Z`）。
- `GET /api/crm/meta/tracked-fields` 以机器可读形式返回同一份注册表（含类型与是否参与版本推导），便于前端与联调方对齐。

---

## 四、接口

所有接口都要求 `X-Org-Id`（UUID）：**缺失或全空白即 403 失败关闭**，不会退化为跨租户查询；跨租户访问统一 404，不泄露存在性（唯一的例外是存在性探测 `/exists`，它在数据范围外恒返回 `{"exists": false}`，同样不泄露）。

| 方法 | 路径 | 权限码 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/crm/contracts` | `crm.contract.write` | 建合同，写 `action=create` 留痕 |
| GET | `/api/crm/contracts/{id}` | `crm.contract.read` | 合同详情 |
| PATCH | `/api/crm/contracts/{id}` | `crm.contract.write` | 改字段（含 `file_key`），写 `action=update` |
| POST | `/api/crm/contracts/{id}/terminate` | `crm.contract.write` | 终止：`status`、`terminated_at`、`terminate_reason` |
| POST | `/api/crm/contracts/{id}/esign/events` | `crm.contract.esign` 或 `X-Service-Token` | 电子签回调写入点 |
| GET | `/api/crm/contracts/{id}/file-versions` | `crm.contract.read` | 文件版本列表（裸数组） |
| GET | `/api/crm/contracts/{id}/exists` | `crm.contract.read` | 存在性探测：`{"exists": bool}`，跨租户恒为 `false` |
| GET | `/api/crm/contracts/{id}/history` | `crm.contract.read` | 留痕，游标分页（默认 20、最大 100） |

权限码与数据范围由 S2-IAM 下发；本仓库用 `X-Actor-Permissions`（逗号或空格分隔）做桩，登录态/令牌解析的对接点在 `app/deps.py::get_scope`。

### 手工自检（curl，服务起在 8123）

```bash
ORG=11111111-2222-3333-4444-555555555555
READ=(-H "X-Org-Id: $ORG" -H "X-Actor-Permissions: crm.contract.read")
WRITE=(-H "X-Org-Id: $ORG" -H "X-Actor-Permissions: crm.contract.read,crm.contract.write")

# 建单（返回 id）
curl -s -X POST http://127.0.0.1:8123/api/crm/contracts "${WRITE[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"contract_no":"HT-2026-DEMO-001","amount_fen":4500000,"status":"active","file_key":"vault/contracts/demo-v0.pdf"}'

# 改文件版本（重复三次不同 file_key）后查版本列表
curl -s -X PATCH http://127.0.0.1:8123/api/crm/contracts/<id> "${WRITE[@]}" \
  -H 'Content-Type: application/json' -d '{"file_key":"vault/contracts/demo-v1.pdf"}'
curl -s http://127.0.0.1:8123/api/crm/contracts/<id>/file-versions "${READ[@]}"

# 电子签回调（服务间：X-Service-Token 或 crm.contract.esign）
curl -s -X POST http://127.0.0.1:8123/api/crm/contracts/<id>/esign/events \
  -H "X-Org-Id: $ORG" -H "X-Actor-Id: esign-gateway" -H "X-Actor-Permissions: crm.contract.esign" \
  -H 'Content-Type: application/json' \
  -d '{"event_id":"EV-1","flow_id":"FLOW-1","to_status":"sent","seq":1}'

# 留痕分页
curl -s "http://127.0.0.1:8123/api/crm/contracts/<id>/history?limit=3" "${READ[@]}"
```

OpenAPI：`GET /docs`、`GET /openapi.json`（服务启动后）。

### 文件版本

`GET /api/crm/contracts/{id}/file-versions` 从 `file_key` 的历次变化推导，返回裸数组：

```json
[
  {"version": 1, "file_key": "vault/contracts/demo-v1.pdf", "uploaded_at": "2026-12-13T15:30:02.470000Z", "uploaded_by": "u-sales-007", "is_current": false},
  {"version": 2, "file_key": "vault/contracts/demo-v2.pdf", "uploaded_at": "2026-12-13T15:30:02.482000Z", "uploaded_by": "u-sales-007", "is_current": false},
  {"version": 3, "file_key": "vault/contracts/demo-v3.pdf", "uploaded_at": "2026-12-13T15:30:02.494000Z", "uploaded_by": "u-sales-007", "is_current": true}
]
```

版本号从 1 递增，只有当前文件 `is_current=true`；本单不做文件上传/下载。文件被清空（`PATCH {"file_key": null}`）时不会产生版本行：历史版本仍可追溯，但此时没有 `is_current=true`（当前确实没有文件）。

### 留痕分页

`GET /api/crm/contracts/{id}/history?limit=3&cursor=eyJzIjo3fQ`

```json
{
  "items": [ { "id": "...", "seq": 7, "action": "event", "actor_type": "service",
               "actor_id": "esign-gateway", "reason": "to_status=signed;flow_id=FLOW-DEMO-2026",
               "operation_id": "esign:EV-DEMO-0004:applied",
               "changes": {"esign_status": {"before": "viewed", "after": "signed"}},
               "before": {...}, "after": {...}, "created_at": "...Z", "request_id": "..." } ],
  "next_cursor": "eyJzIjo0fQ",
  "has_more": true,
  "limit": 3
}
```

分页键是每个合同自己的单调序号 `seq`（不是时间戳），因此同毫秒写入也不会重复或漏行；`cursor` 非法、超长、含控制字符，或 base64 内嵌的 `seq` 超出 BIGINT 范围，一律 400 信封。`limit` 超出区间按 `[1, 100]` 夹紧，非数字是 422 信封。

---

## 五、电子签事件：谁 / 何时 / 从什么到什么 / 由哪个事件触发

`POST /api/crm/contracts/{id}/esign/events`

```json
{"event_id": "EV-DEMO-0001", "flow_id": "FLOW-DEMO-2026", "to_status": "sent",
 "seq": 1, "occurred_at": "2026-12-01T02:00:00Z",
 "file_key": "vault/contracts/demo-signed.pdf", "sign_date": "2026-12-05"}
```

处理结果写两类留痕，**每条都回答四个问题**：

| 结果 | action | actor_type / actor_id | reason | operation_id | changes |
| --- | --- | --- | --- | --- | --- |
| 已应用 | `event` | `service` / 回调主体（默认 `esign-gateway`） | `to_status=<状态>;flow_id=<flow_id>` | `esign:<event_id>:applied` | 真实字段差分 |
| 被忽略 | `event` | `service` / 同上 | `esign_ignored` | `esign:<event_id>:ignored` | `{}` |

- **谁**：`actor_type=service`、`actor_id` 为回调主体（`X-Actor-Id`，缺省 `esign-gateway`）。
- **何时**：`created_at`（UTC，`Z` 结尾），配合入参 `occurred_at` 可对账平台侧时间。
- **从什么状态到什么状态**：`before` / `after` 全量快照 + `changes` 仅含变化字段（`{"esign_status": {"before": "sent", "after": "viewed"}}`）。
- **由哪个外部事件触发**：`operation_id` 直接携带外部 `event_id`，同时 `reason` 携带 `flow_id`。

### 忽略判定顺序（`app/esign.py::decide`）

1. `event_id` 已被记录（重复投递）→ `duplicate_delivery`
2. 携带 `seq` 且 `seq <= 已应用的最大 seq` → `out_of_order_seq`
3. 目标状态等级低于当前等级 → `out_of_order_status`（终态不会被回退）
4. 目标状态等级等于当前等级 → `noop`（同状态重复事件）

等级表：`none/draft=0 < sent=1 < viewed=2 < signed/rejected/expired/canceled=3`。忽略的具体原因通过响应体的 `ignored_reason` 返回，而留痕里的 `reason` 严格固定为 `esign_ignored`，便于与平台按固定字符串对账。

### 幂等（重复投递不产生重复留痕）

去重键是 `(org_id, object_type, object_id, operation_id)` 上的唯一约束 + 写前查重。每个外部 `event_id` 至多产生 **两条** 留痕（一条 applied、一条 ignored），无论平台投递多少次：

- 第 1 次投递 → 写 applied；若这条事件本身就该忽略（乱序 / 重复 / 终态 / 无变化），则写 1 条 ignored
- 第 2 次投递 → 若第 1 次是 applied，再补 1 条 `esign_ignored`（这就是"被幂等忽略的事件也留痕"）；若第 1 次已经是 ignored，则直接命中去重、不新增行
- 第 3 次及以后 → 唯一约束命中，`recorded=false` / `deduplicated=true`，留痕不再增长

被去重的投递也不消耗序号：`seq` 与合同上的 `rev`（= 留痕条数）始终一一对应，不会出现空洞。

响应字段：`applied`（是否改变状态）、`ignored_reason`、`recorded`（本次是否新增行）、`deduplicated`（是否被去重）、`history_id`。重复投递始终返回 200，避免电子签平台因 4xx 无限重试。

---

## 六、对接点（未合入工单按签名写桩）

| 依赖工单 | 本仓库的桩 | 合入时替换点 |
| --- | --- | --- |
| 企业变更历史 `crm_change_log` / `record_change(session, object_type, object_id, action, before, after, actor, reason=None, operation_id=None)` | `app/history.py::record_change`（签名完全一致）、`app/models.py::CrmChangeLog`（同表结构） | 直接换实现，调用方 `service.write_trail` 无需改动 |
| S2-IAM 身份/角色/数据范围、权限码 `crm.contract.read` | `app/deps.py::get_scope`（`X-Org-Id` / `X-Actor-Id` / `X-Actor-Permissions`），失败关闭 | 换成真实令牌解析，返回同样的 `Scope` |
| 文件上传/下载 | 不实现；`file_key` 由文件工单写入，本单只做逐版留痕与版本推导 | `PATCH /api/crm/contracts/{id}` 的 `file_key` 字段 |

`record_change` 桩从 `session.info` 读取三个请求级上下文（真实实现由变更历史工单的 scope 提供同样三个值）：`org_id`（租户，缺失即 `RuntimeError`，绝不写无主数据）、`crm.change_seq`（每对象单调序号，缺省时回退 `max(seq)+1`）、`request_id`（链路追踪）。写前查重 + savepoint 兜底，重复 `operation_id` 返回 `None` 且不污染外层事务。

---

## 七、边界与已知取舍

- **文件版本的 create 边界**：版本序列来自 `file_key` 的**变更**（`action != 'create'` 的行）。因此 `file_key` 变更 3 次恒为 3 个版本，与建单时是否带初始文件无关；若建单后从未变更过 `file_key`，则把建单时的文件作为第 1 版返回（`uploaded_at` 取 `created_at`）。这是"变更 3 次 = 3 个版本"的确定性口径。
- **PATCH 无实际变化不写留痕**（`changed=false`），避免轮询式前端制造噪音；因此同值重复 PATCH 不会新增版本。
- **seq 由数据库分配，写事务先拿锁**：每条留痕的 `seq` 用 `UPDATE crm_contract SET log_seq = log_seq + 1` 在写事务里原子领取，并由数据库返回新值，而不是先读进 Python 再插入，因此并发写不会拿到重复序号，`/history` 的 keyset 分页不重不漏。写接口在读取合同前还先执行 `lock_contract_for_write`：SQLite 用一条 no-op `UPDATE` 取得数据库写锁（SQLite 只串行化提交，不串行化"读—改—写"），PostgreSQL 用 `SELECT ... FOR UPDATE`；两种后端下并发 PATCH 的 `before`/`after` 都构成线性链（`tests/test_sequence.py::test_concurrent_patches_keep_the_trail_linear`）。
- **PATCH 显式传 `null` 是 422**：`contract_no` / `amount_fen` / `status` / `esign_status` 在库里是 NOT NULL，省略字段表示"不改"，显式 `null` 按校验错误拒绝；把 `contract_no` 改成同租户已存在的编号返回 409 `contract_no_conflict`，事务整体回滚、不留痕。
- **终止后不可改**：合同进入 `terminated` 后再 PATCH 返回 409（重复终止同样 409），保证终态留痕唯一。终止的"检查是否已终止 + 置为终止"是同一条条件 `UPDATE ... WHERE status <> 'terminated'`：并发重复终止只有一个成功，其余 409，且只写一条 terminate 留痕（该并发回归测试在 `tests/test_terminate.py`）。
- **不做日期加法**：只做 `start_date <= end_date` 比较，因此 `0001-01-01` / `9999-12-31` 两端极值都安全。
- **数据范围是谓词的一部分**：所有读写都把 `org_id` 放进 WHERE，而不是"查出来再过滤"。
- 生产建议：`X-Org-Id` 由网关从登录态注入、禁止外部直连；`X-Service-Token` 仅用于电子签回调网络区。

---

## 八、验收对照

| 验收条目 | 用例 | 断言要点 |
| --- | --- | --- |
| 1. 被忽略的乱序电子签事件也有一条 `reason=esign_ignored` 的历史 | `tests/test_esign_events.py::test_out_of_order_event_writes_esign_ignored_history` | `action=event`、`actor_type=service`、`reason=esign_ignored`、`changes=={}`、`before==after`、`operation_id=esign:EV-ORDER-LATE:ignored` |
| 2. `file_key` 变更 3 次后返回 3 个版本，且只有最后一个 `is_current=true` | `tests/test_file_versions.py::test_three_file_key_changes_produce_three_versions`（另含"建单无初始文件"与"建单带初始文件"两种口径） | `len==3`、`version==[1,2,3]`、`is_current==[false,false,true]`、字段集合与规格一致 |
| 3. 终止合同后历史中含 `status` 与 `terminate_reason` 的变化 | `tests/test_terminate.py::test_terminate_writes_status_and_reason_changes` | `changes.status=={"before":"active","after":"terminated"}`、`changes.terminate_reason.after==原因`、`changed_fields` 含两者 |

另含：重复投递幂等（`test_duplicate_delivery_does_not_grow_the_trail`、`test_redelivering_an_already_ignored_event_adds_no_row`）、分页遍历不重不漏（`tests/test_history.py`）、序号由数据库原子分配且并发 PATCH 的留痕为线性链（`tests/test_sequence.py`）、并发重复终止只留一条终态记录（`tests/test_terminate.py::test_concurrent_terminate_records_exactly_one_transition`）、`record_change` 契约（`tests/test_record_change.py`）、无 500 加固矩阵（`tests/test_hardening.py`：22 组建单畸形载荷 + 4 组 PATCH 显式 null + 15 个单点用例，覆盖 header/日期/NUL/BIGINT/404/405/重复编号；`tests/test_history.py` 另覆盖游标 `seq` 超 BIGINT）。

---

## 九、统一错误信封

任何非 2xx 都是同构 JSON（含 404/405/校验失败/最后的 500 兜底），并带 `request_id` 与响应头 `X-Request-Id`：

```json
{"error": {"code": "permission_denied", "message": "...", "details": [{"required": "crm.contract.read"}]},
 "request_id": "3f6f0c1a9b6d4b9c8b2a5e0d1c7a4f21"}
```

常用 `code`：`data_scope_missing`、`invalid_data_scope`、`invalid_header`、`permission_denied`、`invalid_service_token`、`contract_not_found`、`contract_no_conflict`、`contract_terminated`、`already_terminated`、`invalid_cursor`、`invalid_date_range`、`validation_error`、`method_not_allowed`、`not_found`、`internal_error`。
