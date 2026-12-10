# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |
| POST | /v1/flight/query | 航班原题查询 `{issue,page,title}`（宽度归并、带圈严格区分） |
| POST | /v1/flight/slip | 借阅签 `{raw,page,issue}`，返回 `status/volumes/pull` 调卷单 |
| POST | /v1/flight/verify | 四人并发核对本期 48 张校样（editor 及以上） |
| POST | /v1/flight/stage | 暂存某期改题为草稿（editor 及以上） |
| POST | /v1/flight/publish | 凭 `receipt_no` 单独换版（publisher）；同号同内容重试不新增版次 |
| POST | /v1/flight/demo | 一键返回航班叙述全部核验项（viewer 可调用） |
| POST | /v1/flight/issues | 各报期版次、草稿与校样状态 |
| POST | /v1/flight/receipts | 换目录回执列表 |

航班接口的读操作（query/slip/demo/issues/receipts）要求 `viewer` 及以上；
`verify`/`stage`/`activate`/`seed` 要求 `editor` 及以上；`publish` 要求
`publisher`。航班工作台状态库默认取主库同目录的 `flight.sqlite3`，可用
`FLIGHT_DB` 覆盖。

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。
