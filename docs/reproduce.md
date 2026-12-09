# 复现步骤（三层）

本单是纯后端数据处理，不含模型推理、不含外部服务、不含 GPU。三层分别是：

## 层 1 — 离线闸门（不需要数据库、不需要网络）

```sh
python3 -m pip install -r requirements-dev.txt   # 版本全部精确固定，无 range
sha256sum -c SHA256SUMS                          # 样例/夹具/答案文件指纹
make sample                                      # 预演 40 行并与 expected_result.json 逐字节比对
python3 -m ruff check --force-exclude crm tests
python3 -m mypy crm tests
python3 -m pytest tests/test_privacy.py tests/test_contract_ledger_mapper.py::test_sample_reproduces_without_a_database -q
```

预期：`All checks passed!` / `Success: no issues found in 21 source files` / 全部 passed。
这一层只做静态检查与"用虚构夹具预演 40 行样例"，不连任何数据库。

## 层 2 — 真实 PostgreSQL 16（TCP + SCRAM-SHA-256）

```sh
export DATABASE_URL='postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/DATABASE'
export CONTRACT_LEDGER_AS_OF=2026-12-09
sh scripts/test.sh
```

`scripts/test.sh` 依次执行（脚本变量可覆盖：`PG_BASE` 数据目录、`PG_PORT` 端口、`PG_BIN`/`PG_LIB` 二进制与库、`PG_TEMPLATE` 预置集群模板；没有模板时用 `initdb` 新建集群，本沙箱因 uid 无 passwd 记录无法运行 initdb，因此用 `PG_TEMPLATE` 复制）：

1. `scripts/pg_start.sh` — 复制干净模板集群、设 SCRAM 口令、`127.0.0.1` 上起 PostgreSQL 16.4（打印 `select version()`）；
2. 清空 `public` schema（证明"从空库安装"）；
3. `alembic upgrade head` + `alembic check`（`No new upgrade operations detected`）；
4. `ruff` → `mypy` → `pytest`；
5. 退出时 `scripts/pg_stop.sh` 关闭实例（不留残余 postgres 进程）。

实测输出见 `docs/test-results.txt`（`77 passed`）。

## 层 3 — 真实 HTTP 端点

```sh
export DATABASE_URL='postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/DATABASE'
python3 -m alembic upgrade head
python3 -m uvicorn crm.main:app --port 8080
```

```sh
# 前置条件
curl -s "http://127.0.0.1:8080/api/v1/orgs/$ORG_ID/imports/prerequisites" | python3 -m json.tool

# 预演（不写库）
curl -s -X POST "http://127.0.0.1:8080/api/v1/orgs/$ORG_ID/imports/contract-ledger?mode=dry_run" \
  -F "file=@samples/contract_ledger_40.csv" | python3 -m json.tool | head -30

# 提交
curl -s -X POST "http://127.0.0.1:8080/api/v1/orgs/$ORG_ID/imports/contract-ledger?mode=commit" \
  -F "file=@samples/contract_ledger_40.csv" | python3 -m json.tool | head -20
```

测试里已覆盖真实 HTTP 往返：`tests/test_api_contract_ledger.py` 用 `TestClient` 跑同一套 ASGI 应用（上传、限流、批次明细、跨租户 404、企业搜索）。

## 层 4（可选）— 真实模型路径

本单不含任何模型、LLM 调用或向量检索；`crm/` 下没有 HTTP 客户端，也没有 `openai/anthropic` 等 SDK（`tests/test_privacy.py` 断言）。因此"离线模型 / 真实模型"两层对本单为空，不需要额外的模型网关或缓存。

## CI

`.github/workflows/ci.yml`：Python 3.11 与 3.12 两个矩阵，各自带 `postgres:16` 服务容器，跑迁移 → lint → 类型 → 全量 pytest → 样例预演与答案文件比对。
