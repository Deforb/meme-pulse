# MemePulse（梗脉）

中文热梗榜。从 B 站公开综合热门里筛出正在使用的梗，只保留可点回原帖核对的热度信号，支持本地规则与 OpenAI 兼容模型两种判断方式。

## 快速开始（Windows PowerShell）

在项目根目录运行，需要 Python 3.11+ 与 `uv`。

```powershell
uv run python -m memepulse collect
Start-Process -FilePath (Resolve-Path -LiteralPath .\index.html).Path
```

`collect` 抓取 B 站公开综合热门、把观测结果写入 `data/memepulse.sqlite3`，并生成静态页面 `index.html`。

| 命令 | 说明 |
| --- | --- |
| `uv sync --frozen` | 按 `uv.lock` 同步锁定依赖（可选，首次运行也可由 `uv run` 自动完成） |
| `uv run python -m memepulse collect` | 采集一次；未配置模型变量时走规则，任一项非空时走模型 API |
| `uv run python -m memepulse collect --judge rules` | 强制使用本地规则，忽略已有的模型配置 |
| `uv run python -m memepulse collect --judge api` | 强制使用模型 API；配置不全或非法时预检报错 |
| `uv run python -m memepulse render` | 离线读取 SQLite 重建 `index.html`，不联网、不调用模型、不重排 |
| `uv run python -m unittest discover -v` | 运行离线固定样例与本机回环测试，不访问外部服务 |

退出码：`0` 表示成功（含重放已有成功记录及 `render`）；`1` 表示采集或模型判断失败（含重放已有失败记录）；`2` 表示模型配置缺失或非法。

## 模型配置

API 模式调用 OpenAI 兼容的非流式 Chat Completions JSON mode 接口（超时 90 秒）。推荐在项目根目录创建 `.env`（UTF-8）：

```powershell
if (-not (Test-Path -LiteralPath .\.env)) { Copy-Item -LiteralPath .\.env.example -Destination .\.env }
notepad .\.env
uv run python -m memepulse collect --judge api
```

`.env` 从当前工作目录读取，按 `utf-8-sig` 解码且关闭变量插值（密钥中的 `$` 等字符不会被展开）。同名进程环境变量优先级更高，**显式设为空字符串也会覆盖 `.env` 中的值**。以下三项必须同时配齐：

- `MEMEPULSE_BASE_URL`：OpenAI 兼容服务地址，可填 `v1` 基址或完整 `/chat/completions` 地址；仅允许 HTTPS 或本机回环 HTTP（`localhost` / 回环 IP），禁止包含用户信息、查询参数、片段、空白或控制字符。
- `MEMEPULSE_MODEL`：模型名称。
- `MEMEPULSE_API_KEY`：API 密钥，仅允许可见 ASCII 字符。

未显式传入 `--judge` 时，只要上述三项合并后任一项非空，就默认进入 API 模式；三项不全或校验不通过时，程序会在打开数据库和请求 B 站前退出（退出码 `2`），不会静默回退到规则。`.env` 及 `.env.*`（除 `.env.example` 外）均已被 `.gitignore` 忽略，请勿提交或将密钥内容发到聊天中。

若只想在当前 PowerShell 会话临时生效（关闭窗口即失效），可交互式输入以避免密钥进入命令历史：

```powershell
$env:MEMEPULSE_BASE_URL = Read-Host 'Base URL'
$env:MEMEPULSE_MODEL = Read-Host 'Model'
$env:MEMEPULSE_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'API Key' -AsSecureString)).Password
```

## 数据来源

来源为 B 站公开综合热门接口 `https://api.bilibili.com/x/web-interface/popular?ps=20&pn={页码}`，无需登录。每批最多抓取 6 页、每页 20 条（最多 120 条），页间间隔 1.1 秒，单页超时 20 秒，接口返回 `no_more` 时提前结束。热榜仅作候选池，筛选后才生成榜单。

接口返回非 0 `code`、空列表，或任一页请求/解码/字段校验失败，都会终止本批并记录一次 `source` 阶段失败，不写入零热度，也不覆盖最近一次成功榜单。

## 筛选与排序

### 规则模式（`rules`）

- **去重与过滤** 按 BVID 去重（保留首次出现），并排除新闻、营销、影评、活动、课程、测评、仅上热搜等标题，避免把作品名或活动名当成梗。
- **别名合并** 对标题做紧凑归一化（NFKC 后仅保留字母、数字与汉字并转小写），按词典别名合并，每条视频至多归属一个梗（同时命中时取最长别名）。另外，1–6 个汉字开头且含「管这叫……？」的反问标题会归并到「你管这叫…」词条。维护别名或新增词条请编辑 `memepulse/lexicon.py` 中的 `LEXICON`（`LexiconEntry`）。
- **新梗提取** 只在鬼畜、空耳、音MAD、二创、整活、玩梗语境中，从引号内或「空耳」标记后提取 2–12 个字符的中文短语，并排除书名号、作品形态词与常见角色称谓后缀；提取项始终留在「待确认」，解释留空。
- **确认门槛** 命中明确词典且满足「单条视频至少 50,000 赞」或「至少 2 位不同非空作者使用」时进入「热梗榜」，否则进入「待确认」。

### 模型模式（`api`）

- **整批判断** 按 BVID 去重（保留首次出现）后一次性调用模型。提示词只传原帖编号、标题、分区及最近最多 80 个历史词条名称与编号；不传点赞、播放、作者、BVID、链接或历史解释，并对 `<DATA>` 内的 `<`、`>` 做转义以防注入。
- **严格校验与回填** 校验 JSON 结构、必填/额外字段、类型、孤立代理字符、编号范围与全局唯一性、名称长度（≤ 40）与解释长度（≤ 200）、禁含链接或 BV 号，以及 `existing_index` 与梗名归一化键一致性。通过后按编号回填真实原帖与互动数据，不采信模型生成的链接或数字。
- **词条归并与准入** 不依赖人工词典准入；历史词条仅用于同义归并与稳定 `key` 对齐（复用时保留原规范名，新梗生成 `llm:<比对键>`），不会阻止新梗发现或自动把未出现的旧词条放回榜单。对齐到同一 `key` 的分组会自动合并。
- **确认门槛** 仅当模型判为明确可复用梗（`clear_meme=true`）且满足「单条原帖至少 50,000 赞」或「至少 2 位不同非空作者使用」时进入「热梗榜」；其余候选进入「待确认」。

### 排序

两种模式共用同一套分层与排序规则：先按确认状态分层（热梗榜在前），再按代表视频点赞降序、播放量降序、稳定梗键升序；组内原帖按点赞降序、播放量降序、BVID 升序。每梗只取代表视频的互动数据，不跨视频累加，也不把接口返回顺序当作官方排名。

## 历史与更新

SQLite 数据库（`data/memepulse.sqlite3`）包含四张表：`posts` 按 BVID 保存原帖，`memes` 保存梗词条，`runs` 记录成功/失败批次，`heat_snapshots` 保存每梗每视频的热度快照。`runs` 通过 `method`（`rules`/`api`）和 `failure_stage`（成功为空，失败为 `source`/`llm`）记录筛选方式与失败阶段。

初始化旧库时若缺少对应列，会自动补齐 `runs.method`（默认 `rules`）和 `runs.failure_stage`，并仅在首次补齐 `failure_stage` 时把旧失败记录回填为 `source`，原有榜单与快照保持不变。

- **观测与幂等** 默认以抓取结束时的 UTC 时间（微秒精度）作为 `observed_at`。正常每次采集都会追加新快照并保留旧快照；同一平台与 `observed_at` 重复写入时保持幂等，不覆盖历史、不重复调用模型（若已有失败记录则直接返回退出码 `1`，不自动重试）。只有最新成功批次会更新 `posts` 与 `memes` 元数据，补录更早批次不会覆盖当前榜单。
- **页面与告警** 页面按北京时间展示最近一次成功采集时间与筛选方式徽标；超过 6 小时显示「数据已过期」，前端脚本每 30 秒及页面恢复可见时会自动重检。失败晚于最近成功时页面顶部显示告警，后续采集成功即解除。`source` 失败原始条数记 `0`；`llm` 失败记录已抓取条数、不写快照、不降级到规则，页面保留上次成功榜单（无成功记录时显示准确空态）。

## 项目结构

- `memepulse/`：核心包，包含 `__main__.py`（CLI）、`source.py`（抓取）、`models.py`（数据模型）、`lexicon.py`（词典）、`rules.py`（规则与共享排序）、`llm.py`（模型配置与请求）、`judge.py`（模型判定与校验）、`storage.py`（SQLite 存储）、`page.py`（页面渲染）及 `board.html`（单页模板）。
- `tests/`：按模块对应的离线 `unittest` 测试。
- 修改页面样式、文案或脚本请编辑 `memepulse/board.html`（以及 `memepulse/page.py`），再执行 `render`；勿直接修改生成的 `index.html`。

## 局限

- 只接入 B 站综合热门，不覆盖全站或站外热梗。
- 规则模式依赖标题与人工词典，可能漏掉未收录或标题未显式写梗的视频。
- 模型模式仅根据标题、分区和最近历史词条名判断，无法核验音频、画面或站外语境，仍可能误判；历史词条只用于归并，不代表人工确认。
- 互动数字仅代表采集时刻的快照，不等同于官方排名或真实流行度。
- 当前范围不含多平台采集、定时调度、起源追踪、趋势曲线和预测。
