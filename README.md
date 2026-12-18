# 合同抽取与风险审查平台

上传合同 → 解析（含扫描件 OCR）→ 规则检索 → 逐块抽取 → 人工复核 → 导出；另提供合同风险审查 / 多轮对话（支持甲方 / 乙方立场，基于 `knowledge_base/` 检索证据）。

不依赖之前的网关，模型由平台自己直连（DeepSeek 官方 / 本地 Ollama）。

产品路线图与待办见 [docs/ROADMAP.md](docs/ROADMAP.md) 和 [docs/issues.md](docs/issues.md)；第一次参与先看 [docs/ONBOARDING.md](docs/ONBOARDING.md)。

> 本文按 Issue #51 更新，反映合并组 1/2/3 合入后的行为。

## 技术栈

- Python 3.12 + FastAPI + Uvicorn
- SQLite（文档、抽取结果、规则、复核记录）
- PyMuPDF（PDF）、python-docx（Word）、RapidOCR（扫描件 OCR）
- LangChain + langchain-openai（function calling 约束结构化输出）
- rank-bm25（规则检索）
- 原生 HTML / CSS / JavaScript 前端，无构建步骤

## 目录

```
contract-platform/
├── app/
│   ├── api.py              HTTP 接口与静态页面挂载
│   ├── config.py           配置、模型解析、密钥来源
│   ├── errors.py           平台统一错误（PlatformError）
│   ├── store.py            SQLite 读写
│   ├── parsers.py          PDF / DOCX / TXT 解析与扫描件 OCR
│   ├── chunking.py         按条款边界分块
│   ├── rules.py            规则库与 BM25 检索
│   ├── review.py           合同风险审查 / 多轮对话（甲乙方立场）      ← 合并组-2
│   ├── knowledge_base.py   清洗版知识库检索入口                       ← 合并组-1
│   ├── extraction.py       提示词、结构化抽取、合并校验
│   ├── pipeline.py         抽取编排
│   ├── queue.py            批量抽取队列
│   ├── llm.py              模型客户端
│   ├── fields.py           12 个字段定义
│   ├── templates.py        字段模板
│   ├── rule_history.py     规则版本历史
│   ├── prompts/
│   │   └── review_system.md  合同风险审查提示词                       ← 合并组-2
│   └── main.py             启动入口
├── knowledge_base/         清洗版知识库（仅入清洗后的 md）             ← 合并组-1
│   ├── 01_审查规则与核心法条/
│   ├── 02_官方标准示范合同库/
│   └── 03_实务案例合同库/
├── web/                    前端页面（含风险审查 / 对话入口）           ← 合并组-3
├── samples/                测试合同（含 knowledge_base/ 补充样本）
├── tests/                  核心测试与评测基线
├── data/                   SQLite、上传文件、导出文件（不进版本库）
└── config.json             模型、分块与审查参数
```

> `knowledge_base/` 只纳入清洗后的 md；`.quality_fix/` 备份与原始 `01~04` 未清洗目录（pdf/doc/xlsx）不进版本库。

## 本地启动

```bash
cd contract-platform

# 首次（Python 3.12）
py -3.12 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt

# 启动
.venv/Scripts/python -m app.main
```

打开 http://localhost:8100 。

## 容器部署（推荐）

前置条件：已安装 Docker Desktop / Docker Engine，并确认 `docker compose version` 可用。

Windows PowerShell：

```powershell
cd contract-platform
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

macOS / Linux：

```bash
cd contract-platform
bash scripts/start.sh
```

脚本会自动：从 `.env.example` 生成 `.env`（如果不存在）、构建镜像、后台启动容器、等待容器 healthcheck 变为 `healthy`。看到 `Service is up: http://localhost:<PORT>` 即可访问。

- 健康检查：`http://localhost:<PORT>/api/health`
- 端口：`.env` 中的 `PORT` 同时决定宿主端口和容器监听端口，默认 `8100`；修改后无需改代码或 Compose 文件
- `.env` 值支持引号和行尾注释；仅当 `#` 前是空白时才视为注释，引号内的 `#` 会保留
- 数据目录：宿主机 `./data` 挂载到容器 `/app/data`，SQLite、上传文件、导出文件都在这里，不会丢失
- 容器以非 root 用户（UID 1000）运行；Linux 上若 `data/` 属主不是 1000:1000 但当前用户可写，脚本会警告后继续；若后续写入失败，执行 `sudo chown -R 1000:1000 data`
- API Key：在 `.env` 里填 `DEEPSEEK_API_KEY`；不填则使用本地 Ollama
- 停止服务（只停容器，不删镜像和数据）：

  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1
  ```

  ```bash
  bash scripts/stop.sh
  ```

### 可选：使用本地 Ollama

Ollama 在 Compose 里是独立 profile，默认不启动，避免拉取大模型拖慢首次部署。

容器内默认 `OLLAMA_BASE_URL` 指向宿主机：

```text
http://host.docker.internal:11434/v1
```

在 Windows/macOS 上 Docker Desktop 会自动提供该域名；Linux 上 Compose 已配置 `host-gateway`。

本地直接运行 `python -m app.main` 时，默认仍使用 `config.json` 中的 `http://127.0.0.1:11434/v1`。`.env` 中的 `OLLAMA_BASE_URL` 可覆盖它，并支持引号和行尾注释；但 `.env.example` 默认把该行注释掉，避免用容器地址覆盖本地运行。

如果要改用 Compose 里的 Ollama 容器，请在 `.env` 中覆盖：

```text
OLLAMA_BASE_URL=http://ollama:11434/v1
```

然后启动 profile：

```bash
docker compose --profile ollama up -d
docker compose exec ollama ollama pull qwen3:8b-8k
```

容器化部署从启动到健康检查通过通常 1–3 分钟；首次构建需要下载基础镜像和 Python 依赖。

## 界面

顶部刊头 + 左侧卷宗登记簿 + 右侧校样页，主从结构：

- 卷宗：文档列表、批量任务队列与进度、抽取状态、字段清单、边注（告警 / 规则）、人工复核
- 风险审查：选择甲方 / 乙方立场，输入问题与合同进行审查 / 多轮对话，结果以 Markdown 呈现       ← 合并组-3
- 规则：表格式规则清单、批量导入、命中测试
- 设置：渠道 Key、模型可用性

直接用地址定位：`/#documents`、`/#review`、`/#rules`、`/#settings`。

## 配置模型

- 云端：在「设置」里填 DeepSeek API Key（保存到 `data/settings.json`），或复制 `.env.example` 为 `.env` 填写 `DEEPSEEK_API_KEY`。
- 本地：启动 `ollama serve`，模型 `qwen3:8b-8k`，不需要 Key。
- 读取顺序：设置页保存的 Key → 环境变量 → 项目 `.env`。
- 默认 `deepseek-flash`；不可用时自动回退 `local-qwen`，结果里会标注「已回退模型」。

## 抽取链路

```
上传 → 解析（含扫描件 OCR）→ 入队 → 后台并发领取 → 分块(1800 字/块，重叠 150) → 规则检索(BM25)
     → 逐块 function calling 抽取 → 合并打分 → 交叉校验 → 落库 → 人工复核 → 导出
```

抽取提示词按**分层**组织（来自合并组 2）：

- **原生底线（最高优先级）**：任何情况下不得违背；与自定义规则冲突时一律以本层为准。
- **自定义抽取规则（次优先级）**：仅在符合原生底线的前提下适用，与其冲突时服从原生底线。

### 批量任务队列

- 单次最多上传 100 份；超限接口返回 400
- 队列状态：`queued`（排队）/ `running`（处理中）/ `succeeded`（成功）/ `failed`（失败）/ `cancelled`（已取消）
- 失败任务可在队列面板单独重试，排队中任务可取消
- 并发上限由 `config.json` 的 `queueConcurrency` 控制，默认 2；`queuePollSeconds` 控制前端轮询间隔，默认 1 秒
- 任务持久化在 SQLite（`jobs` 表）；服务重启后未完成任务会自动重新排队

### 字段模板

- 内置「通用合同」模板包含 12 个字段：合同名称、甲方、乙方、标的与内容、合同金额、付款方式、履行期限、违约责任、解除条件、争议解决、生效条件、签署日期
- 模板由字段列表组成，每个字段包含 `key`、标签、提示、是否多值；抽取时据此生成结构化输出 schema 与提示词，换合同类型不需要改代码
- 上传区可切换模板；设置页可新建/编辑模板（key 用小写字母开头，仅含小写字母、数字、下划线）
- 每次抽取记录 `templateId`、模板名与版本号，历史结果不受模板后续修改影响；内置模板可编辑但不可删除
- 新建模板示例：`{"name":"租赁合同","fields":[{"key":"lessor","label":"出租人","hint":"甲方全称"}]}`

可靠性设计：

- 缺失字段明确标记，不允许模型补全
- 合并时同一字段多块命中按关键词与完整度打分
- 校验付款节点合计与合同总额、签署日期格式、起止日期顺序
- 不再对字段原文引用做强制回查 / 回查失败丢弃（该逻辑已移除）

## 合同风险审查 / 多轮对话

由合并组 2 提供，合并组 3 接入前端入口。按指定立场（甲方 / 乙方）对合同做整体风险审查或回答问题，可基于 `knowledge_base/` 检索相关法条与实务证据，支持多轮对话上下文。

- 立场：仅支持 `甲方` / `乙方`。
- 正文来源：传 `documentId`（后端解析并缓存原文）或直接传 `text`。
- 超长正文：`config.json` 的 `reviewMaxChars` 控制送入模型的正文上限（默认 16000 字）；超出时截断为前 N 字并在结果中标记 `truncated: true`，提示中后段需分段审查，不据此断言整份合同缺失条款。
- 检索：缺省调用 `knowledge_base.py` 的 `retrieve_review_context`；未命中时仍可基于合同正文与通用法律实务作答。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 服务状态、模型、字段定义 |
| GET | `/api/models` | 可用模型列表 |
| GET/POST | `/api/templates` | 字段模板列表 / 新建 |
| PUT/DELETE | `/api/templates/{id}` | 更新（版本 +1）/ 删除（内置模板不可删） |
| GET | `/api/settings` | 渠道配置状态 |
| POST | `/api/settings/provider` | 保存渠道 Key |
| GET/POST | `/api/documents` | 列表 / 上传 |
| GET/DELETE | `/api/documents/{id}` | 详情 / 删除 |
| GET | `/api/documents/{id}/text?page=1` | 按页读取已解析文档的原文文本（前端原文对照用，不参与强制回查） |
| POST | `/api/documents/{id}/extract` | 202 入队抽取任务（可指定 `model`、`templateId`），返回 `job` |
| POST | `/api/jobs` | 批量入队（最多 100 份，可指定 `templateId`），返回 `jobs` |
| GET | `/api/jobs` | 任务列表与并发上限 |
| DELETE | `/api/jobs` | 清空任务 |
| GET | `/api/jobs/{id}` | 单个任务详情 |
| POST | `/api/jobs/{id}/retry` | 重试失败任务 |
| POST | `/api/jobs/{id}/cancel` | 取消排队中任务 |
| GET | `/api/extractions/{id}` | 抽取结果与复核记录 |
| POST | `/api/extractions/{id}/review` | 人工复核 |
| GET | `/api/extractions/{id}/export?format=xlsx\|json` | 导出（xlsx 列：字段 / 取值 / 页码 / 人工复核） |
| POST | `/api/review` | 合同风险审查 / 对话（详见下表） |
| GET/POST | `/api/rules` | 规则列表 / 新建 |
| PUT/DELETE | `/api/rules/{id}` | 更新 / 删除 |
| GET | `/api/rules/{id}/versions` | 规则版本历史 |
| POST | `/api/rules/split` | 规则拆条（草稿） |
| POST | `/api/rules/import` | 批量拆条导入（草稿） |
| POST | `/api/rules/search` | 命中测试 |

> 抽取结果不再对字段原文引用做强制回查 / 回查失败丢弃（组 3 已移除该逻辑）；`GET /api/documents/{id}/text` 接口仍保留，仅供前端按页读取原文对照，不再用于抽取校验。

### POST /api/review

请求体（JSON）：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `documentId` | string | 二选一 | 已上传文档 id，后端解析并取缓存原文 |
| `text` | string | 二选一 | 直接提供的合同正文（与 `documentId` 至少有一个） |
| `party` | string | 是 | 立场，仅 `甲方` / `乙方` |
| `question` | string | 否 | 具体问题；缺省走整体风险审查 |
| `history` | array | 否 | 多轮上下文，形如 `[{"role":"user\|assistant","content":"..."}]` |
| `model` | string | 否 | 模型别名；缺省用 `config.json` 的 `defaultModel` |

返回字段：

| 字段 | 说明 |
| --- | --- |
| `party` | 本次审查立场 |
| `answer` | 模型返回的 Markdown 审查意见 |
| `modelRequested` | 请求指定的模型别名 |
| `modelUsed` | 实际使用的模型别名 |
| `provider` | 渠道（deepseek / ollama） |
| `fallback` | 是否发生模型回退 |
| `truncated` | 正文是否因超长被截断 |
| `truncatedChars` | 截断阈值（未截断为 0） |
| `latencyMs` | 本次耗时（毫秒） |

错误码：

| HTTP | code | 说明 |
| --- | --- | --- |
| 400 | `invalid_text` | 待审正文为空 |
| 400 | `invalid_party` | 立场不是甲方 / 乙方 |
| 400 | `invalid_history` | `history` 格式错误 |
| 404 | `document_not_found` | `documentId` 不存在 |
| 422 | `empty_document` | 解析后正文为空 |
| 502 | `review_failed` | 模型调用失败 |

## 测试

```bash
.venv/Scripts/python tests/test_core.py
```

覆盖规则 CRUD/检索、字段模板 CRUD 与自定义字段合并、PDF/DOCX/TXT 解析、扫描件 OCR、分块、合并校验、上传与接口，以及批量队列的入队、成功、失败重试、取消与启动恢复。

### 评测基线

`tests/evaluate.py` 跑 `tests/eval/cases.json` 里的标注用例，输出字段准确率、引用校验通过率与证据定位率：

```bash
python tests/evaluate.py                                    # 全量，报告写到 reports/
python tests/evaluate.py --case payment-table               # 只跑单条
python tests/evaluate.py --baseline reports/baseline.json    # 与基线对比
python tests/evaluate.py --check-labels                     # 只校验标注是否真的出现在原文里
```

- 标注格式：每个字段给一组必须全部命中的片段，比较前统一 NFKC 并去空白
- `absent` 里的字段必须留空，凭空补全同样算错
- 脚本会真实调用模型，不在 CI 中运行；`reports/baseline.md` 为当前基线

## 限制

- 扫描件 / 图片型 PDF 已支持 RapidOCR 识别；首次加载模型较慢，单文档 OCR 页数上限 50、`config.json` 之外由 `parsers.py` 常量控制 dpi=200、超时 120 秒，超过上限的页面会跳过并提示
- 单文件 20MB、PDF 300 页、分块上限 40 块
- DOCX 没有页码概念，证据统一标记第 1 页
- 合同风险审查送入模型的正文上限为 `reviewMaxChars`（默认 16000 字），超长只审前 N 字，中后段需分段审查
- 单机单用户，没有登录与权限体系
- 批量入队一次最多 100 份；队列并发默认 2，避免模型接口限流
