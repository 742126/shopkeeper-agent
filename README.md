# Shopkeeper Agent · 电商问数

输入「本月华东地区的订单数、GMV 和平均订单金额是多少？」。样例订单截至 2025-03-31，因此本月指 2025 年 3 月。按照一笔订单一行的口径，预期结果为 **17 笔订单、27,011.00 元成交额、1,588.88 元平均订单金额**。

本项目基于 [didilili/shopkeeper-agent](https://github.com/didilili/shopkeeper-agent/tree/8045fa4) 二次开发，保留 [MIT 许可](LICENSE)。原项目提供数仓、LangGraph 工作流、检索框架和问数界面。此版聚焦双模式运行、历史数据时间基准、维度值同步、SQL 复检和可复现回放。

## 检索与答案评测

在 [30 道业务题](evaluation/README.md)上关闭模型扩词，相同问题下比较仅字段召回与字段、指标、取值三路召回。必要字段找全的题数由 20 道增至 29 道，平均候选字段数从 9.93 增至 11.27。这里衡量 SQL 生成前的检索覆盖。评分脚本还支持导入预测结果，分开计算执行成功率与答案一致率。

构建索引后运行 `uv run python -m app.scripts.evaluate --out tmp/retrieval.json`，即可检查每道题的漏召字段。详见[逐题报告](evaluation/retrieval.json)。

## 先跑一遍固定回答的回归测试

准备 Python 3.14、uv。以下命令在项目根目录运行。首次构建会下载 BAAI/bge-small-zh-v1.5，在 CPU 上编码。回放替换语言模型回复，不需要模型 API 密钥。已缓存模型时可设置 HF_HUB_OFFLINE=1。

~~~sh
uv sync --locked
uv run python -m unittest discover -s tests -v
uv run python -m app.scripts.build_meta_knowledge -c conf/meta_config.yaml
uv run python -m app.scripts.replay
~~~

[回放脚本](app/scripts/replay.py) 通过 FastAPI TestClient 调用 POST /api/query，实际运行 LangGraph、BGE、Qdrant 和数据库。三个 PASS 分别对应正常查询、错误字段修正后成功、修正仍错时阻止执行。最后一条故意触发错误日志。测试检验分支处理与结果，不衡量真实大模型的准确率。

## 交互查询

复制 .env.example 为 .env，在本地填写 LLM_API_KEY。默认使用 DeepSeek 的 OpenAI 兼容接口，模型和地址见 [配置文件](conf/app_config.yaml)。在线提问会将问题、相关元数据和样例取值发送给模型服务商，并可能产生费用。只使用演示数据。

~~~sh
uv run uvicorn main:app --host 127.0.0.1 --port 8000
~~~

访问 [本机页面](http://127.0.0.1:8000/)。要使用 React 流程图，在 frontend 目录执行 pnpm install --frozen-lockfile 和 pnpm build，然后启动后端。未构建时提供静态演示页。也可以按 [前端说明](frontend/README.md) 单独启动开发服务器。接口以 SSE 依次返回 progress、result 或 error 事件。

## 数据与执行链路

| 模式 | 元数据和数仓 | 字段、指标 | 字段取值 |
| --- | --- | --- | --- |
| local，默认 | SQLite 的 meta、dw 两个文件 | BGE 与本地 Qdrant | 独立的本地 Qdrant 集合 |
| services | MySQL 的 meta、dw 两个库 | BGE 与本地 Qdrant | Elasticsearch 关键词精确匹配加权与全文检索 |

- [元数据配置](conf/meta_config.yaml) 定义一张订单事实表、四张维度表、GMV 和 AOV。SQLite 与 MySQL 演示集各含相同的 112 笔订单，示例姓名为演示字段。GMV 取订单金额之和，AOV 取每笔订单金额的算术平均数。若切换到商品明细粒度，需先按订单汇总。
- [索引构建](app/services/meta_knowledge_service.py) 将提示词示例限制为每列 10 个，独立同步配置中标记的维度值。10 列去重后共有 74 对字段与取值，直接复用示例上限只能覆盖 58 对。固定 ID 使同一批数据可重复写入，暂未做源端删除传播。两个模式的文件目录独立。
- [图编排](app/agent/graph.py) 并行召回字段、指标和取值，按字段 ID 合并，补回指标依赖与关联键。过滤后注入数仓日期区间、方言及版本。相对时间使用样例订单最大日期，实际业务需要单独约定时间与数据延迟的处理方式。
- [数仓访问](app/repositories/mysql/dw/dw_mysql_repository.py) 通过 SQLGlot 检查单条读查询和允许的表，执行 EXPLAIN。失败可让模型修正一次，[修正节点](app/agent/nodes/correct_sql.py) 再做同样校验，仍失败便停止。即使 SQL 能执行，也需要参考结果验证口径与连接关系。

## 可选的 MySQL 和 Elasticsearch 模式

本机安装 Docker Compose，设置 .env 中 SHOP_MODE=services、SHOP_MYSQL_PASSWORD 和 MYSQL_ROOT_PASSWORD，使用两个不同的本地开发密码。若端口占用可修改 SHOP_MYSQL_PORT 和 SHOP_ES_PORT。初始化 SQL 仅在全新的 MySQL 数据卷上运行。

~~~sh
docker compose --env-file .env -f docker/compose.yaml up -d --wait
uv sync --locked --extra services
uv run --extra services python -m app.scripts.build_meta_knowledge -c conf/meta_config.yaml
uv run --extra services python -m app.scripts.check_values
uv run --extra services python -m app.scripts.replay
uv run --extra services uvicorn main:app --host 127.0.0.1 --port 8000
~~~

[实时检查](app/scripts/check_values.py) 要求在干净的 ES 索引中有 74 条记录，检索「华东」首条命中 dim_region.region_name。停止应用后执行 docker compose --env-file .env -f docker/compose.yaml down 即可停止服务并保留卷。

**验证范围**　本地版已通过 19 项测试、三条固定模型回复回放及前端构建。另用独立 MySQL 8.4 实例检查了初始化、元数据重复写入、参考查询和数仓拒写。ES 自动化测试采用 HTTP 模拟，覆盖索引创建、批量写入、搜索请求与单项失败。发布前未运行真实 ES、整套 Compose 环境或付费模型。

**使用边界**　单机演示使用内嵌 Qdrant，不要同时启动构建脚本与后端，使用一个进程。Compose 的 ES 关闭了鉴权，端口只绑定本机。应用没有多租户隔离、查询耗时与返回量预算，不能直接面向公网或真实业务库。凭据只放在本地环境，不要提交 .env、运行日志和数据库。
