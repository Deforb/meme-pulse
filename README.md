# MemePulse（梗脉）

中文热梗榜。先从 [**梗百科**](https://space.bilibili.com/1544008396) 和 [**梗指南**](https://space.bilibili.com/94510621) 的视频里找梗，再看近 30 天热度如何。

## 快速开始（Windows PowerShell）

在项目根目录运行，需要 Python 3.11+、`uv` 和 Git。建议将 FFmpeg 放在 PATH 中，供无字幕时的本地语音识别使用。

```powershell
uv run python -m memepulse collect
Start-Process -FilePath (Resolve-Path -LiteralPath .\index.html).Path
```

`collect` 默认读取两位 UP 主各自最新的 2 条投稿，包含全部分 P。首次本地识别可能需要下载模型并耗时数分钟。成功后写入 `data/memepulse.sqlite3`，并生成静态页面 `index.html`。

| 命令 | 说明 |
| --- | --- |
| `uv sync --frozen` | 按 `uv.lock` 同步锁定依赖（可选，首次运行也可由 `uv run` 自动完成） |
| `uv run python -m memepulse check-cookie` | 单独检查 B 站登录状态，不读写数据库或投稿冷却记录，不请求投稿。退出码 0 表示已登录，1 表示未登录，2 表示无法判断 |
| `uv run python -m memepulse collect` | 采集一次；未配置模型变量时走规则，任一项非空时走模型 API |
| `uv run python -m memepulse discover` | 增量更新投稿和梗的缓存，按模型配置选择发现方式，不查热度、不改榜单 |
| `uv run python -m memepulse discover --judge api --reanalyze BV1unC3z6Edd BV1uR1kzvEVH` | 用本地已完成的中文逐字稿重算指定投稿，只请求模型，不访问 B 站、不重新转写 |
| `uv run python -m memepulse refresh` | 只用已保存的梗重新搜索、审核并生成榜单，不请求投稿列表、详情或字幕 |
| `uv run python -m memepulse collect --limit 5` | 每位 UP 主取最新 5 条投稿 |
| `uv run python -m memepulse collect --source popular` | 显式使用旧的综合热门标题筛选流程 |
| `uv run python -m memepulse collect --judge rules` | 强制使用本地规则，忽略已有的模型配置 |
| `uv run python -m memepulse collect --judge api` | 强制使用模型 API；配置不全或非法时预检报错 |
| `uv run python -m memepulse render` | 离线读取 SQLite 重建 `index.html`，不联网、不调用模型、不重排 |
| `uv run python -m unittest discover -v` | 运行离线固定样例与本机回环测试，不访问外部服务 |

退出码 `0` 表示成功，`1` 表示采集或模型判断失败，`2` 表示参数或配置有误。

## 投稿数量与分步采集

项目根目录的 `.env` 可为两位 UP 主分别设置最新投稿数量。例如第一位取 5 条，第二位取 3 条，每条包含全部分 P。

```dotenv
MEMEPULSE_UP_LIMIT_1544008396=5
MEMEPULSE_UP_LIMIT_94510621=3
```

优先级从高到低为 `--limit`、同名进程环境变量、`.env`。默认每人 2 条，取值必须为正整数。`discover --limit 5` 和 `collect --limit 5` 都会临时把两位的上限设为 5。修改上限后，在下次成功读取对应 UP 主列表时生效。

- **增量发现** 只复用已标记为中文的发现记录。以 UID 和 BV 号为键，一个视频的全部分 P 成功后立即保存结果，没有识别到梗也会缓存。调小上限不会删除历史缓存。重新扩大范围时可以直接复用。
- **定向重算** 切换发现方式不会自动重算中文缓存。用 `discover --reanalyze` 后跟一个或多个 BV 号，可重算当前列表中已完成且视频库仍保留逐字稿任务的投稿。此选项与 `--limit` 互斥。逐条保存，失败时保留该条原结果并停止。
- **从旧版升级** 旧版发现记录没有语言标记，`refresh` 会跳过这些记录。首次运行 `discover` 或 `collect` 时会重新分析选中范围内的旧记录，视频库仍可复用已有的中文逐字稿。历史榜单保持原样。
- **独立刷新** `refresh` 按每位 UP 主最近一次取到的投稿列表，读取其中已分析完成的视频。页面显示各自的实际覆盖数。某条视频或另一位 UP 主失败时，已保存的部分仍可单独刷新。搜索和模型失败会保留上次成功榜单。
- **冷却** 两位 UP 主共享视频库的投稿冷却时间。终端显示本机预计恢复时间和剩余秒数。冷却期间可运行 `refresh`，搜索接口仍可能独立受限。仅查看上次结果用 `render`，无需联网。
- **登录** `BILIBILI_COOKIE` 用于 B 站 API，填入本机有效的 Cookie 请求头内容。可选的 `BILIBILI_COOKIES_FILE` 供 yt-dlp 使用，应指向已有的 Netscape 格式文件。两者按需填写，不要提交登录信息。显示“已配置”只表示已读到配置，不代表登录验证通过。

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

`collect`、`discover` 和 `refresh` 未显式传入 `--judge` 时，只要上述三项合并后任一项非空，就默认进入 API 模式。三项不全或校验不通过时，程序会在打开数据库和请求 B 站前退出（退出码 `2`），不会静默回退到规则。`.env` 及 `.env.*`（除 `.env.example` 外）均已被 `.gitignore` 忽略，请勿提交或将密钥内容发到聊天中。

若只想在当前 PowerShell 会话临时生效（关闭窗口即失效），可交互式输入以避免密钥进入命令历史：

```powershell
$env:MEMEPULSE_BASE_URL = Read-Host 'Base URL'
$env:MEMEPULSE_MODEL = Read-Host 'Model'
$env:MEMEPULSE_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'API Key' -AsSecureString)).Password
```

## 从讲解视频发现梗

1. 使用 [bili-video-understanding](https://github.com/Deforb/bili-video-understanding) 0.3.0 读取投稿，沿用库的批量限速和冷却。每个分 P 都指定 `AnalysisOptions(language="zh")`，只取中文人工或 AI 字幕，取不到时用本地 faster-whisper 按中文转写。关闭必剪云端转写和库自带的 AI 总结。没有中文逐字稿时保留为待重试。首次导入会检查 `data/uploads/<UID>/` 和 `data/uploads/<UID>/zh/` 下的清单，只接受全部分 P 均为中文的有效清单。
2. `api` 模式下，`discover` 和投稿渠道的 `collect` 会将每个待分析分 P 的标题、分 P 标题和完整编号中文逐字稿发给配置的模型。模型直接提取主讲梗名和字幕编号，支持多梗。程序校验编号、梗名和字幕依据，允许标题词的部分读音匹配及 XX 实例，用本地时间轴生成讲解链接。模型失败不回退。`--judge rules` 只在本地识别「某某是什么梗」等句式和完整同音词，不发送逐字稿。
3. 模型在同一次字幕分析中返回每个梗的含义、使用场景、相关人物或作品、典型例句、检索关键词和标题变体。程序把它们写入 `data/memepulse.sqlite3` 的 `upload_cache.discoveries` JSON 中的 `profiles`，按讲解来源保留。例句可能是仿写，人物和作品名也可能受语音转写影响。例句不作为独立投稿计数。
4. 投稿渠道的 `collect` 和 `refresh` 保留原名搜索。`api` 复用背景中的关键词和变体，仅对没有背景的旧记录或规则记录按讲解标题补生成检索建议。要补齐旧投稿背景，可用 `discover --judge api --reanalyze` 后跟 BV 号。每梗最多补查两个关键词、增加四个标题变体。模板优先搜索固定部分和符合句式的具体例句。每个查询只取 B 站视频搜索首页，保留最近 30 天的独立投稿，排除两位讲解者、讲解视频、课堂卡片及部分营销标题，按 BV 号去重。
5. `rules` 只按完整梗名或原有别名匹配。`api` 还匹配变体和模板，XX 可替换为 1 至 24 个归一化后的字符。完整词形优先，再按固定部分从长到短匹配。有背景时，标题也可分散命中同一检索词的全部组成部分（合计至少四个字符）。每条视频只分配一次。
6. `api` 模式下，有背景且标题只命中 0 或 1 条时，直接把该梗原名和扩展词搜到的独立视频与标题命中项合并，逐梗核验。其余情况先审标题匹配项，有背景且首轮没有明确用例时再补查剩余搜索结果。两轮都按 BV 号去重，同一视频只能归入一个梗。
7. 有背景时首轮批审每批最多 4 个梗。模型结合前两份讲解背景、候选编号、标题、分区和搜索接口提供的视频简介判断语义。简介去除搜索高亮、链接和 BV 号，最多保留 400 个字符。缺少简介时依据标题和分区。不会发送原始逐字稿、作者字段和互动量。简介及搜索归属不写入热度快照。只有模型判为明确复用才计入有背景的梗，普通讨论、讲梗科普和同名内容应排除。没有独立用例时只保留讲解位置。

**确认门槛** 每个明确可复用的梗取点赞最高的用例作为代表视频，满足以下任一条件即可上榜，其余进入「待确认」。

- 代表视频至少 50,000 赞。
- 至少 2 位不同作者使用（忽略空作者 ID），且代表视频同时达到 30,000 次播放和 1,000 赞。

两位讲解者的赞和播放都不参与计算。作者数和用例数仅表示本批查到并通过筛选的样本。

**采集失败** 任一 UP 主、分 P 或搜索请求失败都会保留上次成功结果。视频库遇到访问限制会停止批量任务并进入冷却。需要登录时可在本地 `.env` 配置 `BILIBILI_COOKIE`，yt-dlp 可使用 `BILIBILI_COOKIES_FILE` 指向的 Netscape Cookie 文件。请按平台提示完成验证，冷却结束后重新运行。不要提交任何 Cookie 或缓存文件。

## 旧综合热门流程（仅 `--source popular`）

来源为 B 站公开综合热门接口 `https://api.bilibili.com/x/web-interface/popular?ps=20&pn={页码}`，无需登录。每批最多抓取 6 页、每页 20 条（最多 120 条），页间间隔 1.1 秒，单页超时 20 秒，接口返回 `no_more` 时提前结束。热榜仅作候选池，筛选后才生成榜单。

接口返回非 0 `code`、空列表，或任一页请求/解码/字段校验失败，都会终止本批并记录一次 `source` 阶段失败，不写入零热度，也不覆盖最近一次成功榜单。

### 规则模式（`rules`）

- **去重与过滤** 按 BVID 去重（保留首次出现），并排除新闻、营销、影评、活动、课程、测评、仅上热搜等标题，避免把作品名或活动名当成梗。
- **别名合并** 对标题做紧凑归一化（NFKC 后仅保留字母、数字与汉字并转小写），按词典别名合并，每条视频至多归属一个梗（同时命中时取最长别名）。另外，1–6 个汉字开头且含「管这叫……？」的反问标题会归并到「你管这叫…」词条。维护别名或新增词条请编辑 `memepulse/lexicon.py` 中的 `LEXICON`（`LexiconEntry`）。
- **新梗提取** 只在鬼畜、空耳、音MAD、二创、整活、玩梗语境中，从引号内或「空耳」标记后提取 2–12 个字符的中文短语，并排除书名号、作品形态词与常见角色称谓后缀；提取项始终留在「待确认」，解释留空。
- **确认门槛** 只有命中明确词典且达到上述热度门槛的梗才进入「热梗榜」，其余进入「待确认」。

### 模型模式（`api`）

- **整批判断** 按 BVID 去重（保留首次出现）后一次性调用模型。提示词只传原帖编号、标题、分区及最近最多 80 个历史词条名称与编号；不传点赞、播放、作者、BVID、链接或历史解释，并对 `<DATA>` 内的 `<`、`>` 做转义以防注入。
- **严格校验与回填** 校验 JSON 结构、必填/额外字段、类型、孤立代理字符、编号范围与全局唯一性、名称长度（≤ 40）与解释长度（≤ 200）、禁含链接或 BV 号，以及 `existing_index` 与梗名归一化键一致性。通过后按编号回填真实原帖与互动数据，不采信模型生成的链接或数字。
- **词条归并与准入** 不依赖人工词典准入；历史词条仅用于同义归并与稳定 `key` 对齐（复用时保留原规范名，新梗生成 `llm:<比对键>`），不会阻止新梗发现或自动把未出现的旧词条放回榜单。对齐到同一 `key` 的分组会自动合并。
- **确认门槛** 只有模型判为明确可复用梗（`clear_meme=true`）且达到上述热度门槛的梗才进入「热梗榜」，其余进入「待确认」。

## 共用排序规则

两种模式共用同一套分层与排序规则：先按确认状态分层（热梗榜在前），再按代表视频点赞降序、播放量降序、稳定梗键升序；组内原帖按点赞降序、播放量降序、BVID 升序。每梗只取代表视频的互动数据，不跨视频累加，也不把接口返回顺序当作官方排名。

## 历史与更新

SQLite 数据库（`data/memepulse.sqlite3`）中，`posts` 按 BVID 保存用例，`memes` 保存梗词条，`mentions` 单独保存讲解视频与时间点，`heat_snapshots` 保存每梗每个用例的真实热度快照。`runs` 记录批次、发现渠道（`uploaders` 或 `popular`，旧批次默认 `popular`）、筛选方式和失败阶段。离线渲染及失败保留均按成功批次的实际渠道展示。

初始化旧库时若缺少对应列，会自动补齐 `runs.method`（默认 `rules`）和 `runs.failure_stage`，并仅在首次补齐 `failure_stage` 时把旧失败记录回填为 `source`，原有榜单与快照保持不变。

- **观测与幂等** 默认以抓取结束时的 UTC 时间（微秒精度）作为 `observed_at`。正常每次采集都会追加新快照并保留旧快照；同一平台与 `observed_at` 重复写入时保持幂等，不覆盖历史、不重复调用模型（若已有失败记录则直接返回退出码 `1`，不自动重试）。只有最新成功批次会更新 `posts` 与 `memes` 元数据，补录更早批次不会覆盖当前榜单。
- **页面与告警** 页面按北京时间展示最近一次成功采集时间与筛选方式徽标；超过 6 小时显示「数据已过期」，前端脚本每 30 秒及页面恢复可见时会自动重检。失败晚于最近成功时页面顶部显示告警，后续采集成功即解除。`source` 失败原始条数记 `0`；`llm` 失败记录已抓取条数、不写快照、不降级到规则，页面保留上次成功榜单（无成功记录时显示准确空态）。

## 项目结构

- `memepulse/`：核心包，包含 `__main__.py`（CLI）、`discovery.py`（讲解视频与梗定位）、`heat.py`（独立用例检索与审核）、`source.py`（旧热门抓取）、`models.py`（数据模型）、`lexicon.py`（词典）、`rules.py`（规则与共享排序）、`llm.py`（模型配置与请求）、`judge.py`（模型判定与校验）、`storage.py`（SQLite 存储）、`page.py`（页面渲染）及 `board.html`（单页模板）。
- `tests/`：按模块对应的离线 `unittest` 测试。
- 修改页面样式、文案或脚本请编辑 `memepulse/board.html`（以及 `memepulse/page.py`），再执行 `render`；勿直接修改生成的 `index.html`。

## 局限

- 两位 UP 主的选题和投稿频率会影响覆盖范围。口误、同音字、没有明确讲梗句式或仅画面展示的梗可能被误识别或漏掉。
- 热度核验只检查搜索首页，简介可能缺失或截断。仅画面、音频或评论区出现的梗可能遗漏，模型对边界用例的取舍也会变化。
- 互动数字仅代表采集时刻的快照，不等同于官方排名或真实流行度。
- 当前范围不含多平台采集、定时调度、起源追踪、趋势曲线和预测。
