# 【S2-IMP-019】会员空间平台 · 合同台账映射器（ContractLedgerMapper）

合同台账（`source_type=contract_ledger`）的历史数据清洗与导入：把一张"一列四个名字、金额写成 ￥1,200.00、税率写成 6%"的台账，变成要么说明**这一行为什么不可信**、要么写入一份**金额能对得上的合同**。

- 技术栈：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16（迁移不安装任何扩展，见第 12 节）
- 交付：`crm/importers/` 映射器、列名别名表、40 行虚构样例与预期答案文件、77 个测试、README（字段对照与问题代码表）、`docs/test-results.txt`

---

## 1. 一页结论

| 验收标准 | 实现位置 | 测试 |
| --- | --- | --- |
| AC1 会员名册未导入时上传合同台账返回 `PREREQUISITE_MISSING` | `crm/importers/prerequisites.py`，`crm/main.py` 上传端点 | `test_prerequisite_missing_blocks_upload`、`test_prerequisite_checked_before_the_file_is_parsed` |
| AC2 签约主体关联不到企业时该行为 `COMPANY_UNMATCHED`，且企业表行数不变 | `ContractLedgerMapper.resolve`（只读查找，从不 INSERT `crm_company`） | `test_unmatched_company_marks_row_and_keeps_company_count` |
| AC3 税率三种写法都得到 600 | `cleaning.parse_tax_rate_bp` | `test_tax_rate_three_forms_all_give_600`（参数化：`6%` / `0.06` / `6`） |
| AC4 续签链 A → B → A 被识别为 `RENEWAL_CYCLE` | `ContractLedgerMapper._mark_cycles`（第二遍解析） | `test_renewal_cycle_is_detected`、`test_renewal_self_reference_is_a_cycle` |
| AC5 40 行虚构样例的预演结果与预期答案文件逐行一致 | `samples/contract_ledger_40.csv` + `samples/expected_result.json` | `test_sample_matches_expected_file`（数据库路径）、`test_sample_reproduces_without_a_database`（离线路径） |

实测（PostgreSQL 16.4，TCP + SCRAM-SHA-256）：

```
postgres: PostgreSQL 16.4 on x86_64-pc-linux-gnu ...
All checks passed!                      # ruff
Success: no issues found in 21 source files   # mypy
77 passed in 132.96s                    # pytest（含 alembic up/down 往返、数据安全用例）
```

原始输出见 [`docs/test-results.txt`](docs/test-results.txt)；复现步骤见 [`docs/reproduce.md`](docs/reproduce.md)。

---

## 2. 快速开始

```sh
python3 -m pip install -r requirements-dev.txt

export DATABASE_URL='postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/DATABASE'
export ORG_ID='<组织 UUID>'          # 可选：CLI 与接口也可以显式传参
export CONTRACT_LEDGER_AS_OF=2026-12-09   # 可选：状态推导的参考日（不设则取当前日期，时区见下）

python3 -m alembic upgrade head           # 6 张表，不安装任何扩展
python3 -m alembic check                  # No new upgrade operations detected.

# 离线复现答案文件（不需要数据库、不需要网络）：校验输入指纹 → 预演 → 与答案文件逐字节比对
make sample

# 一条命令跑完整质量门（起 PostgreSQL 16 → 空库迁移 → ruff → mypy → pytest）
make gate            # 等价于 sh scripts/test.sh
```

离线预演（不需要数据库，用仓库里的虚构企业/经办人夹具）：

```sh
python3 -m crm.importers.contract_ledger samples/contract_ledger_40.csv \
  --companies samples/companies.csv --staff samples/staff.csv \
  --as-of 2026-12-09 --out /tmp/report.json
cmp /tmp/report.json samples/expected_result.json && echo "与答案文件逐字节一致"
```

> 上面这条命令同时是"离线复现层"：不连库、不联网、不读时钟，输出与 `samples/expected_result.json` 完全相同。

---

## 3. 配置（全部来自环境变量，仓库内无任何凭据）

| 变量 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `DATABASE_URL` | 是 | — | SQLAlchemy DSN（`postgresql+psycopg://...`）；缺失时启动即报错，不使用内置默认口令 |
| `ORG_ID` / `SITE_ID` | 否 | — | 未随请求给出组织时的默认租户；接口路径里的 `org_id` 优先 |
| `CONTRACT_LEDGER_AS_OF` | 否 | 当天 | 状态列留空时的推导参考日（`YYYY-MM-DD`）。固定它，预演就可重复 |
| `CONTRACT_LEDGER_TIMEZONE` | 否 | `Asia/Shanghai` | 取"当天"用的时区 |
| `CONTRACT_LEDGER_MAX_BYTES` | 否 | 8388608（8 MiB） | 单次上传大小上限，超出返回 `413 FILE_TOO_LARGE` |
| `CONTRACT_LEDGER_MAX_ROWS` | 否 | 5000 | 单次上传数据行上限，超出返回 `413 ROW_LIMIT_EXCEEDED` |

依赖版本全部是**精确固定**（`requirements.txt` / `requirements-dev.txt` 里没有 `>=`），配合 `SHA256SUMS`（样例、夹具、答案文件的指纹）与 `make sample`，一个离线评审不必相信我们的转述：指纹对上 + 预演输出与答案文件逐字节相同，两项都自己跑得出来。

---

## 4. 目标对象字段对照（`contract`）

| 目标字段 | 类型 | 含义 | 清洗 |
| --- | --- | --- | --- |
| `contract_no` | `varchar(64)`，自然键 | 合同编号 | NFKC 全角转半角、去掉全部空白、转大写；空 → `CONTRACT_NO_MISSING` |
| `title` | `varchar(255)` | 合同名称 | 去首尾空白、压缩内部空白 |
| `company_id` | `uuid` → `crm_company.id` | 签约主体 | 先信用代码、再名称 `match_key`；未命中 → `COMPANY_UNMATCHED`（**不新建企业**） |
| `contract_type` | `varchar(32)` + CHECK | 合同类型 | 会员服务 / 工位租赁 / 办公室租赁 / 场地使用 / 增值服务 → 5 个枚举值；其他 → `other` + `CONTRACT_TYPE_UNKNOWN` |
| `signed_on` | `date` | 签订日期 | 多格式解析；无法解析 → `DATE_INVALID` |
| `start_on` | `date` | 开始日期 | 同上；晚于结束日期 → `DATE_ORDER` |
| `end_on` | `date` | 结束日期 | 同上 |
| `amount_fen` | `bigint`（分） | 合同金额（含税） | 通用金额清洗：去 `￥/¥/,/空格/元`、全角转半角、四舍五入到分；负数或非数字 → `AMOUNT_INVALID` |
| `tax_rate_bp` | `int`（基点，600 = 6%） | 税率 | `6%`/`0.06`/`6` → 600；`免税` → 0；空 → NULL；其他 → `TAX_RATE_INVALID`（保留合同，税率为空） |
| `payment_cycle` | `varchar(16)` + CHECK | 付款周期 | 月付/季付/半年付/年付/一次性 → `monthly/quarterly/semiannual/annual/one_time`；其他 → `PAYMENT_CYCLE_UNKNOWN` |
| `deposit_fen` | `bigint`（分） | 押金/保证金 | 同金额清洗；无法解析 → `DEPOSIT_INVALID` |
| `status` | `varchar(16)` + CHECK | 合同状态 | 草稿/履行中/已到期/提前终止/已续签 → `draft/active/expired/terminated/renewed`；空 → 按日期推导；与日期矛盾 → `STATUS_DATE_CONFLICT` |
| `renewed_from_id` | `uuid` → `crm_contract.id` | 续签自 | 第二遍解析：原合同编号在本次台账中则关联，否则 `RENEWAL_REF_MISSING`；成环 → `RENEWAL_CYCLE` |
| `handler_user_id` | `uuid` → `crm_staff_user.id` | 经办人 | 先工号、再姓名 `match_key`；未命中 → `HANDLER_UNKNOWN` |

每一张业务表还统一带 `id(UUID)`、`org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`（软删除）；金额一律整数分。

---

## 5. 列名别名表（`crm/importers/aliases.py`）

| 目标字段 | 接受的列名 |
| --- | --- |
| `contract_no` | 合同编号、合同号、协议编号、协议号、`contract_no` |
| `title` | 合同名称、合同标题、名称、`title` |
| `company` | 签约主体、客户名称、承租方、签约公司、企业名称、`company` |
| `credit_code` | 信用代码、统一社会信用代码、社会信用代码、纳税人识别号、`credit_code` |
| `contract_type` | 合同类型、业务类型、类型、`contract_type` |
| `signed_on` | 签订日期、签署日期、签约日期、`signed_on` |
| `start_on` | 开始日期、生效日、生效日期、起始日、起租日、`start_on` |
| `end_on` | 结束日期、到期日、到期日期、终止日、止租日、`end_on` |
| `amount_fen` | 合同金额、含税金额、总价、合同总价、金额、合同金额(元)、含税金额(元)、`amount_fen` |
| `tax_rate_bp` | 税率、增值税率、税率(%)、`tax_rate_bp` |
| `payment_cycle` | 付款周期、付款方式、结算周期、付款频次、`payment_cycle` |
| `deposit_fen` | 押金、保证金、押金金额、保证金(元)、`deposit_fen` |
| `status` | 合同状态、状态、履约状态、`status` |
| `renewal_source_no` | 续签自、原合同编号、续签自合同编号、上一份合同编号、`renewal_source_no` |
| `handler` | 经办人、负责人、业务员、经办人员、`handler` |
| `remark` | 备注、说明、摘要、`remark` |

表头匹配时：NFKC、去掉全部空白、去掉末尾括号单位（`合同金额（元）`→`合同金额`）、大小写不敏感。
一个字段被两列同时占用时**第一列生效**，第二列记入 `duplicated_columns`；完全认不出的列记入 `ignored_columns`——两者都会出现在预演报告里，不静默丢弃。
只有 `合同编号` 是必需的；没有它的文件直接以 `400 MISSING_REQUIRED_COLUMN` 拒绝（没有自然键就无法去重/续签）。

---

## 6. 专属清洗规则

### 6.1 合同编号（自然键）
`NFKC` 全角转半角 → 去掉**所有**空白 → 大写：

| 输入 | 规范值 |
| --- | --- |
| `  mc-2025-0300  ` | `MC-2025-0300` |
| `ＭＣ－２０２３－０００３` | `MC-2023-0003` |
| `mc 2025 0300` | `MC20250300` |

> 注意最后一行：本单规则是"去空格"，不是"空格等同于连字符"。因此 `MC 2025 0300` 与 `MC-2025-0300` 是两个自然键；这是工单原文的规则（去空格、全角转半角、转大写）的直接结果，README 在此显式写明，避免上游误判。

### 6.2 签约主体
1. 有信用代码：`NFKC` + 去空白 + 大写后查 `crm_company.credit_code`；
2. 没有（或查不到）：`match_key` = 名称 NFKC + 小写 + 去空白与标点，查 `crm_company.match_key`；
3. 都查不到 → `COMPANY_UNMATCHED`（error，该行不写入），**绝不 INSERT 企业**；
4. 同名多家企业时只按信用代码判定；没有信用代码的同名行按"未匹配"处理，不猜。

### 6.3 金额与押金
`NFKC` → 去掉 `￥ ¥ $ , 空白 元` 与 `RMB/CNY` → 四舍五入到 0.01 → ×100 取整为分。
`1,200.00` → `120000`；`９,８００．００` → `980000`；`88,000.00元` → `8800000`；空 → NULL；`N/A`、`(1,200.00)`（会计负数）、`两个月租金` → error。
带 `万`/`亿` 单位的金额（`12万元`）一律 `AMOUNT_INVALID`：去掉单位会把它变成 100 元，换算成人分需要按"万元/亿元"另行确认，不在本单的自动清洗里。

### 6.4 税率
| 输入 | 结果 |
| --- | --- |
| `6%` / `6` / `0.06` | 600 |
| `6.5%` | 650 |
| `0.6%` | 60（百分号优先于小数解读） |
| `0.6` | 6000 |
| `免税` / `免征` | 0 |
| 空 | NULL（不报问题） |
| 其他 | `TAX_RATE_INVALID`（warning，合同仍写入，税率为空） |

### 6.5 日期、状态、期限
- 日期接受 `2023-01-05`、`2023/2/1`、`2023.03.01`、`20230301`、`2023年1月5日`（含时间部分时只取日期）；解析失败 → `DATE_INVALID`（error）。
- 开始日期 > 结束日期 → `DATE_ORDER`（error）。
- 签订日期 > 结束日期 → `SIGNED_AFTER_END`（warning）。
- 期限 > 10 年（`end > start + 10 年`，2 月 29 日按 28 日算）→ `TERM_TOO_LONG`（warning）。
- 状态为空 → 按参考日 `as_of` 推导：`as_of < start` → `draft`；`as_of > end` → `expired`；否则 `active`；起止日期都为空则留空。
- 状态与推导矛盾（例：日期已过期但写"履行中"）→ `STATUS_DATE_CONFLICT`（warning），**保留人工填写的状态**；`提前终止`、`已续签` 是人工终态，不与日期冲突。

### 6.6 续签关系（第二遍解析）
全部行解析完后才处理 `续签自`：
- 原合同编号在本次台账里 → 直接关联；
- 不在本次台账、但已在库里（台账按月拆文件导入的常见情形）→ 按已有合同关联，不报警；
- 两处都找不到 → `RENEWAL_REF_MISSING`（warning，行照常写入）；
- 文件里 `续签自` 为空时**不动**已有合同的 `renewed_from_id`（空单元格表示"这次没提供"，不是"要清空"）；
- 沿"我方 → 续签自"单向链走，回到起点即环（`A → B → A`、`A → A`）→ 环上每一行都记 `RENEWAL_CYCLE`（error，环上的行不写入），消息里给出完整链路。
- 5 段链 `LINK-0 … LINK-4` 正常解析，`renewed_from_id` 沿链逐级指向前一份。

### 6.7 自然键与重复
- `(org_id, contract_no)` 上有一条**部分唯一索引**（`deleted_at IS NULL`），数据库层保证同一租户的有效合同编号唯一。
- 同一文件内重复编号：第一行写入，之后的行 `DUPLICATE_CONTRACT_NO`（error）并注明与第几行重复。
- 重复导入同一文件：编号已存在 → 该行动作是 `update`（覆盖字段、保留 id 与续签链），不新增行——**同一份台账导入两次，合同数量不变**。
- 软删除的合同不算"已存在"，会被重新创建（唯一索引带 `deleted_at IS NULL`）。

---

## 7. 问题代码表

`level=error` 的行**不写入**（`action=reject`），并在 `crm_import_row` 留下原因；`warning` 的行照常写入。

| 代码 | 级别 | 触发条件 | 处理 |
| --- | --- | --- | --- |
| `CONTRACT_NO_MISSING` | error | 合同编号为空 | 无法建立自然键，整行拒绝 |
| `COMPANY_UNMATCHED` | error | 信用代码与名称 `match_key` 都匹配不到企业 | 整行拒绝，企业表不新增 |
| `DATE_ORDER` | error | 开始日期晚于结束日期 | 整行拒绝（DB 亦有一条 CHECK 兜底） |
| `DATE_INVALID` | error | 日期无法解析或日期不存在 | 整行拒绝 |
| `AMOUNT_INVALID` | error | 金额非数字或为负 | 整行拒绝 |
| `DEPOSIT_INVALID` | error | 押金非数字或为负 | 整行拒绝 |
| `DUPLICATE_CONTRACT_NO` | error | 文件内重复自然键 | 保留首个，其余拒绝 |
| `RENEWAL_CYCLE` | error | 续签链成环（含自引用） | 环上各行拒绝 |
| `RENEWAL_REF_MISSING` | warning | 续签自的原合同编号不在本次台账 | 写入，`renewed_from_id` 为空 |
| `SIGNED_AFTER_END` | warning | 签订日期晚于结束日期 | 写入，人工复核 |
| `TERM_TOO_LONG` | warning | 期限超过 10 年 | 写入，人工复核 |
| `STATUS_DATE_CONFLICT` | warning | 状态与日期推导矛盾 | 写入，保留填写值 |
| `STATUS_UNKNOWN` | warning | 状态不在五个枚举内 | 写入，状态留空 |
| `CONTRACT_TYPE_UNKNOWN` | warning | 合同类型不在五类内 | 写入，类型记 `other` |
| `PAYMENT_CYCLE_UNKNOWN` | warning | 付款周期不在五种内 | 写入，周期留空 |
| `TAX_RATE_INVALID` | warning | 税率无法解析或超出 0~100% | 写入，税率为空 |
| `HANDLER_UNKNOWN` | warning | 经办人姓名/工号查不到 | 写入，经办人为空 |
| `COLUMN_COUNT_MISMATCH` | warning | 某行列数与表头不一致 | 写入，缺的格子按空处理 |

行级错误以外的文件级错误：`EMPTY_FILE`(400)、`BAD_ENCODING`(400)、`MISSING_REQUIRED_COLUMN`(400)、`FILE_TOO_LARGE`(413)、`ROW_LIMIT_EXCEEDED`(413)、`PREREQUISITE_MISSING`(422)。

---

## 8. HTTP 接口（FastAPI）

统一错误信封：`{"error": {"code": "...", "message": "..."}}`。

| 方法 / 路径 | 说明 |
| --- | --- |
| `GET /healthz` | 健康检查，不泄露任何配置 |
| `GET /api/v1/orgs/{org_id}/imports/prerequisites?source=contract_ledger` | 前置条件状态：`{source_type, required_source, ok, batch_id}` |
| `POST /api/v1/orgs/{org_id}/imports/contract-ledger?mode=dry_run\|commit&site_id=&as_of=` | `multipart/form-data`，字段名 `file`。`dry_run` 200（不写任何表），`commit` 201（写批次、逐行结果、合同） |
| `GET /api/v1/orgs/{org_id}/imports/{batch_id}` | 批次明细与逐行 `action` / `issues`（跨租户 404） |
| `GET /api/v1/orgs/{org_id}/companies/search?q=&limit=` | 按名称/信用代码搜索已有企业（租户内），LIKE 通配符已转义 |

两个请求头由工作台网关注入，服务端强制校验：

- `X-Org-Id`（必填）：网关鉴权后该操作者被允许操作的组织，必须与路径里的 `org_id` 一致，否则 `403`；缺失 `400`。只信路径等于任何调用方改个 URL 就能读别的租户的导入批次，所以这里不只看路径。
- `X-User-Id`（可选）：写入 `created_by`。

关键顺序：**先检查会员名册批次，再读文件内容**。名册未提交时，即使上传的是一个坏文件，也返回 `422 PREREQUISITE_MISSING` 而不是解析错误（`test_prerequisite_checked_before_the_file_is_parsed`）。

预演报告（`dry_run` 与 `commit` 共用同一份结构）：

```json
{
  "source_type": "contract_ledger",
  "file": "contract_ledger_40.csv",
  "sha256": "6e91ba84…",
  "as_of": "2026-12-09",
  "headers": {"contract_no": "合同号", "…": "…"},
  "ignored_columns": [],
  "duplicated_columns": [],
  "summary": {"rows": 40, "create": 37, "update": 0, "reject": 3,
              "error_rows": 3, "warning_rows": 5, "issues": 8},
  "by_code": {"COMPANY_UNMATCHED": 1, "…": 1},
  "rows": [
    {"row_no": 2, "action": "create", "contract_no": "MC-2023-0001",
     "company_matched": true, "status": "expired", "amount_fen": 12000000,
     "tax_rate_bp": 600, "payment_cycle": "annual", "deposit_fen": 1200000,
     "renewed_from": null, "issues": []}
  ]
}
```

`row_no` 是 CSV 的物理行号（表头是第 1 行，第一条数据是第 2 行），运营可以直接跳到 Excel 的对应行。报告里没有时间、没有 uuid、没有 `org_id`：同一份文件在任何环境重复预演都得到同一份 JSON。

---

## 9. 数据模型（6 张表，Alembic 单版本 `70f51f52e43a`）

| 表 | 用途 | 关键约束 |
| --- | --- | --- |
| `crm_company` | 已有会员企业（本单只读） | `(org_id, credit_code)` 有效行唯一；`(org_id, name)` 普通索引 |
| `crm_staff_user` | 经办人（本单只读） | `(org_id, employee_no)` 有效行唯一 |
| `crm_contract` | 合同 | `(org_id, contract_no)` 有效行部分唯一；金额/押金/税率/类型/周期/状态 CHECK；`start_on <= end_on`；`renewed_from_id <> id` |
| `crm_import_batch` | 一次上传（含会员名册批次） | `source_type ∈ {member_roster, contract_ledger}`，`status ∈ {validating, committed, failed}` |
| `crm_import_row` | 逐行结果与问题 | `(batch_id, row_no)` 唯一；`issues`/`raw` 为 JSONB |
| `crm_member_roster_entry` | 已提交会员名册的行（上游工单产物，本单只读） | `batch_id` 索引 |

---

## 10. 集成点（S2-CRM 未就绪，先接口桩）

映射器不直接碰 CRM 表，只经过一个端口（`crm/importers/crm_stub.py`）：

| 端口方法 | 现实现（`DbCrm`） | 接 S2-CRM 时替换为 |
| --- | --- | --- |
| `find_company(credit_code, match_key) -> uuid \| None` | 查 `crm_company`（信用代码优先，同名多家则视为未匹配） | `GET {CRM_BASE_URL}/internal/v1/companies:resolve` |
| `find_staff(employee_no, match_key) -> uuid \| None` | 查 `crm_staff_user` | `GET {CRM_BASE_URL}/internal/v1/users:resolve` |
| `existing_contract_nos(nos) -> set[str]` | 查 `crm_contract`（软删除除外） | `GET {CRM_BASE_URL}/internal/v1/contracts:exists` |
| `create_contracts(rows) -> int` | INSERT `crm_contract` | `POST {CRM_BASE_URL}/internal/v1/contracts:batch` |
| `update_contracts(rows) -> int` | 按自然键 UPDATE | 同上（upsert 语义） |
| `contract_ids(nos) -> dict[str, uuid]` | 回查 id（续签第二遍用） | 同上响应里返回 |
| `set_renewal_links({no: uuid})` | UPDATE `renewed_from_id` | `POST {CRM_BASE_URL}/internal/v1/contracts:renewal-links` |

前置条件由上游"会员名册"工单产出：`crm_import_batch(source_type='member_roster', status='committed')` 且带有名册行。本单只读它，不写它，也不做名册映射（属其他工单）。

---

## 11. 数据、保密与安全

- 仓库内全部为**虚构数据**：14 家虚构企业、5 位虚构经办人、40 行虚构合同；不含真实个人信息、企业信息、手机号、邮箱，不含客户名称。
- 无任何境外第三方 SDK，包内没有 HTTP 客户端；测试断言 `crm/` 下不出现 `requests./httpx./urllib.request/aiohttp/socket` 等出站调用（`tests/test_privacy.py`）。
- 凭据只从环境变量读取；仓库里唯一的 DSN 形态字符串是本地 QA 占位口令 `poc_local_pw@127.0.0.1`，测试断言"不存在非本地、非占位口令的连接串"。
- 迁移不创建任何扩展：私有化部署的数据库账号不必是超级用户（`tests/test_migration.py` 断言迁移后不存在 `pg_trgm`/`vector` 扩展）。
- 租户边界两道：网关注入的 `X-Org-Id` 必须与路径一致（403/400），且每条 SQL 都带 `org_id`。
- 上传大小、行数上限由环境变量控制；文件名不参与任何路径拼接；CSV 用 `csv.reader` 解析，不做公式/宏执行。
- `sha256sum -c SHA256SUMS` 先证明样例与答案文件没被改动，再比对输出；依赖版本精确固定。
- 导入在一个事务里完成；同组织并发导入以 `pg_advisory_xact_lock` 串行化，避免自然键竞争产生重复合同（`test_concurrent_imports_serialise_on_the_natural_key`）。
- 软删除：合同、企业、经办人、批次、行都带 `deleted_at`，查询一律排除软删除行。

---

## 12. 已知限制（明确写出来）

1. **只收 CSV**（UTF-8/带 BOM，或 GB18030），不接受 `.xlsx`。台账从 Excel"另存为 CSV"即可；xlsx 直读需要额外依赖，未在本单范围内。
2. **税率的三种写法之外不做猜测**：`6个点`、`6‰`、`0.06%` 之类不在规则内，按 `TAX_RATE_INVALID` 报出让人工确认，而不是自动换算出可能错误的费率。
3. **同名企业没有信用代码时不猜**：按 `COMPANY_UNMATCHED` 报出。宁可让人补一列信用代码，也不把合同挂到错误的企业上。
4. **不安装任何 PostgreSQL 扩展**：本单没有向量检索，不需要 `pgvector`（那是项目其他模块的依赖）；也不装 `pg_trgm`——它需要超级用户权限，而客户是私有化部署，迁移不该假设有这种权限。企业搜索因此用 `ILIKE`（名称/信用代码）加 `(org_id, name)` 索引；`LC_CTYPE=C` 时 `similarity()` 对中文本就返回 0，装了也用不上（`test_company_search_by_name_and_credit_code` 覆盖名称与信用代码两条路径）。
5. **状态推导需要一个参考日**：`CONTRACT_LEDGER_AS_OF` 固定它。答案文件固定为 `2026-12-09`；生产环境不设时取 `Asia/Shanghai` 的当天。
6. **合同金额为负、或写成"12万元"一律拒绝**：红冲/退款应作为单独单据；带万/亿单位的金额需要人工确认数量级，不做自动换算。
7. **`row_no` 是物理行号**：一条记录内部若有换行（带引号的多行单元格），行号取该记录结束的那一行。

---

## 13. 目录结构

```
crm/
  core.py                  环境变量、引擎、会话、参考日
  main.py                  FastAPI 端点（上传/预演/提交、批次明细、企业搜索）
  models/                  base.py（七列混入）、company.py、contract.py、imports.py
  importers/
    aliases.py             列名别名表 + 表头解析
    cleaning.py            金额/税率/日期/枚举/状态/期限清洗
    prerequisites.py       会员名册批次前置条件
    crm_stub.py            CRM 端口：DbCrm（本单表）与 InMemoryCrm（离线夹具）
    contract_ledger.py     ContractLedgerMapper：parse → resolve → dry_run / commit + CLI
migrations/                Alembic（单版本，不安装任何扩展）
samples/                   40 行样例、别名样例、企业/经办人夹具、预期答案
tests/                     AC 套件（50）+ 接口（14）+ 手算复核（2）+ 迁移往返（1）+ 数据安全（10）
docs/                      test-results.txt、reproduce.md、sample-hand-check.md
Makefile                   install / sample（离线复现）/ check / migrate / gate
SHA256SUMS                 样例与答案文件的指纹（make sample 先校验）
scripts/                   test.sh（质量门）、pg_start.sh、pg_stop.sh、build_sample.py
.github/workflows/ci.yml   Python 3.11/3.12 × PostgreSQL 16
```
