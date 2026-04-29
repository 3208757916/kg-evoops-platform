# KG-EvoOps：基于 Claim 级证据链的实验知识图谱可信演化与智能治理平台

这是一个**完整可运行的上线型 MVP 系统**，实现了：

- 多用户登录与工作区管理
- CSV/TXT 多源数据接入
- 旧知识图谱导入
- Claim 级知识抽取
- 证据链绑定
- 实体消歧与别名管理
- Schema 映射
- 冲突检测与冲突组
- 可信度评分与风险分级
- 更新补丁生成、审核、应用、忽略
- 版本演化、版本快照、版本回滚
- 来源撤销
- 图谱质量评估报告
- 图谱可视化与差异视图
- CSV / JSON / Markdown 导出
- REST API
- Docker 部署文件

## 快速启动

```bash
cd kg_evoops_platform
python run_dev.py
```

浏览器打开：

```text
http://127.0.0.1:8000
```

默认账号：

```text
用户名：admin
密码：admin123
```

## 一键 smoke test

```bash
python tests/smoke_test.py
```

通过时输出：

```text
SMOKE_TEST_OK
```

## Docker 启动

```bash
docker compose up --build
```

然后访问：

```text
http://127.0.0.1:8000
```

## 可选接入本地 Qwen / vLLM

如果本地已有 OpenAI-compatible API：

```bash
export OPENAI_BASE_URL=http://localhost:8000/v1
export OPENAI_MODEL=Qwen3.5-9B
export OPENAI_API_KEY=EMPTY
python run_dev.py
```

LLM 不可用时系统会自动退回规则抽取，保证流程完整可用。

## 核心流程

```text
多源输入
  -> Source Ingestion
  -> Document Parsing
  -> Claim Extraction
  -> Evidence Binding
  -> Entity Resolution
  -> Schema Mapping
  -> Conflict Detection
  -> Trust Scoring
  -> Update Policy
  -> Impact Analysis
  -> Human Arbitration
  -> Version Evolution
  -> Quality Evaluation
  -> Export / API / Graph View
```

## 重要说明

本项目是“可上线 MVP”，不是纯概念代码。后端使用 FastAPI + SQLite，适合单机部署、演示、老师汇报和继续扩展。  
如果要上生产多用户环境，可将 SQLite 替换为 PostgreSQL，并在 Docker Compose 中增加 Redis / MinIO / Nginx。
