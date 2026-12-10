# 榆影报库·微缩卷帧更正

榆影报库的 6 人数字化组把旧报微缩卷的换帧与撤帧通知同步到逐版查帧服务，并可回放上游追补而不复活已撤底片。

交接结果为可扫描的报期版面帧、前后帧校勘依据及撤帧回执。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
python3 -m unittest
```

正常样例首条结果为 `P-003`。异常样例命令报告结构化输入错误。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 航班栏校样查题（《榆岸晚报》24 版）

一天 24 个版面，每版各有一张正刊底片（原题“航班7”，ASCII 7）和一张增刊底片
（原题“航班⑦”，带圈 U+2466），共 48 帧、48 张原题校样。正刊题名分四批（每批
6 版）改录成宽字“航班７”（全角 U+FF17）后，裸串匹配使能查对的校样从 48 一路
跌到 24（只剩 24 张带圈增刊校样）。

修复规则（`app/domain/flight.py`）：

- 只做**宽度归并**：全角 ASCII 区 `７`(U+FF17) 折成 `7`，所以按原题“航班7”
  仍能取到改录为“航班７”的正刊帧（命中依据 `title_match=width_fold`）。
- **不做 NFKC 折叠**：`⑦`(U+2466) 保留独立语义，带圈原题“航班⑦”只认增刊帧；
  若用 NFKC，`⑦` 也会变成 `7`，两类题名会互相串用。
- 借阅签“航班7（外圈不清）”的括号备注是当晚才能鉴定的圈痕信息，不是题名：
  查询结果 `status=ready`、`volumes=["R707"]`（第 7 版正刊卷），库员照卷号开一卷
  即可；不标 `pending_verification`（避免错过当天唯一借阅班车），也不把同版增刊
  卷 `R807` 列入调卷单（避免多开磨损脆片），仅在 `alternatives_not_pulled` 留档。
- 四人并发核对同一期 48 张校样：只读索引 + 线程池，整套耗时 p95 远低于 60ms
  验收线（本机约 1ms 量级）。

一键复现完整叙述（查对演进 48→24→48、并发 p95、借阅签裁决、按期换目录/草稿/
失效/回执幂等）：

```sh
python3 -m app flight demo
```

常用命令（`--flight-db` 默认为 `data/flight.sqlite3`，也可用 `FLIGHT_DB` 覆盖）：

```sh
python3 -m app flight verify --rounds 101      # 48 张并发核校 + p50/p95 耗时
python3 -m app --flight-db data/flight.sqlite3 flight slip examples/flight/slip.json
python3 -m app --flight-db data/flight.sqlite3 flight query examples/flight/flight-query.json
python3 -m app --flight-db data/flight.sqlite3 flight catalog
python3 -m app --flight-db data/flight.sqlite3 flight issues
```

航班帧也已并入主检索目录（`seed` 同时载入 48 条 `FLT-*` 记录与航班版位策略），
可直接走原有查题入口：

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app --actor demo-viewer --role viewer search examples/flight/query-regular.json
python3 -m app --actor demo-viewer --role viewer search examples/flight/query-supplement.json
```

按期换目录规则在 `app/flight/desk.py`（SQLite WAL）：别期未核改题用
`flight stage` 留在草稿；本期核好后用 `flight publish` 凭 `receipt_no` 单独换版，
该期版次才 +1；本期题名一旦变更，绑定旧目录摘要的 48 张旧校样置为 `invalid`，
需重新 `flight verify`；换目录回执丢失后用**同号**重试只读回原回执
（`flight receipts` 可查），不新增版次，同号换内容返回 409。示例：

```sh
python3 -m app --flight-db data/flight.sqlite3 flight stage examples/flight/stage-change.json
python3 -m app --flight-db data/flight.sqlite3 flight publish examples/flight/publish-catalog.json
```

验收测试：`python3 -m pytest tests/test_flight_scenario.py -q`（23 项，含并发
60ms 与 HTTP 角色门控）。

## 业务流程

- 08:30 接收《榆岸晚报》R18 卷帧顺序表。
- 09:00 查找第三版的不连续底片。
- 09:10 校勘员补录错接的 R18-053 帧。
- 09:30 两名校勘员核对跨帧冲突。
- 10:00 从乱序回放撤帧通知并忽略旧重试。
- 10:15 对照版次查找可用重扫帧。

## HTTP 服务

通过环境变量传入三枚不同、长度至少 24 位的 ASCII 令牌。
`viewer` 可查询和反馈，`editor` 可导入和预演，`publisher` 可发布、回滚和审计。
`CATALOG_DB` 指定本地 SQLite 文件。`CATALOG_PORT` 可覆盖 Compose 的宿主机端口。

```sh
export CATALOG_VIEWER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_EDITOR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_PUBLISHER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
docker compose up --build -d
```

默认 Compose 端口为 19831，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。

## 目录结构

```text
app/                  Python 应用入口、命令和 HTTP 服务
  access.py           三角色授权与请求身份
  cli*.py             JSON 子命令、输入解析和错误退出
  http_api.py         ThreadingHTTPServer 与请求并发上限
  protocol.py         版本化 HTTP 路由及 JSON 请求边界
  db.py / schema.py   SQLite WAL 初始化、事务和表约束
  inventory.py        有序输入、软撤回与草稿快照
  postings.py         版本化倒排词项及增量更新
  releases.py         发布代次、校验与回滚
  release_checks.py   样例预演及校验签名
  search.py           请求读取固定代次并分发给领域引擎
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据、航班帧夹具和可用操作
    flight.py        航班题名宽度归并（保留带圈）、48 校样查对、并发 p95、借阅签裁决
    engine.py       在线检索、推荐或答案选择（标题匹配走 flight 归并）
    workflow.py     业务变更校验及生成记录变更
    ledger.py        查询和写入共用的业务规则
  flight/            航班栏按期换目录工作台
    desk.py          多报期草稿/版次、校样绑定失效、回执同号幂等（SQLite WAL）
    cli.py           `python3 -m app flight ...` 子命令
    demo.py          完整叙述的一键端到端核验报告
tests/               unittest 业务规则、并发、发布与端到端测试
  test_flight_scenario.py 航班查题、借阅调卷、60ms 并发、换目录治理与 HTTP/CLI
examples/            正常查询、异常查询、上线操作 JSON 与 examples/flight/ 航班样例
docs/                HTTP 合约和发布运行说明
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
