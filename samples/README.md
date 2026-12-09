# 虚构样例数据 / fictional sample data

本目录的文件全部为**虚构数据**，仅用于本单的导入预演与回归测试：

| 文件 | 用途 |
| --- | --- |
| `contract_ledger_40.csv` | 40 行合同台账样例（5 种合同类型、16 个列名别名中的一种写法、3 行坏数据、1 条三段续签链、4 类 warning） |
| `contract_ledger_aliases.csv` | 同一台账换一套列名别名（`名称`/`承租方`/`合同金额(元)`/`增值税率`/`结算周期`/`负责人`…），证明别名表端到端可用 |
| `companies.csv` | 14 家虚构会员企业（信用代码均为虚构） |
| `staff.csv` | 5 位虚构经办人 |
| `expected_result.json` | `contract_ledger_40.csv` 在 `as_of=2026-12-09`、企业表为本目录 `companies.csv` 时的预演答案，逐字段与本单实现比对 |

说明：

- 企业与个人名称、统一社会信用代码、金额均非真实数据；不含手机号、邮箱、真实个人信息。
- `expected_result.json` 由 `python3 -m crm.importers.contract_ledger samples/contract_ledger_40.csv --companies samples/companies.csv --staff samples/staff.csv --as-of 2026-12-09 --out samples/expected_result.json` 生成，与数据库路径的输出完全一致（`tests/test_contract_ledger_mapper.py` 双向断言）。
- 期望文件不含 org_id、企业 UUID 与任何时钟：同一份 CSV 在任何环境重复预演都得到同一份 JSON。
