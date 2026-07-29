# AgentNews · 支持问答的AI新闻推送智能体

每天定时把约 10 条 AI 新闻摘要（中文标题 + 约 100 字摘要 + 来源 + 链接）主动推送到飞书，并支持在同一聊天窗口里连续追问。基于飞书自建应用长连接，无需公网 IP、域名、HTTPS 或备案。

## 功能一览

| 能力 | 说明 |
| --- | --- |
| 定时推送 | 每天按 `DAILY_PUSH_TIME` 自动抓取、排序、推送卡片 |
| 按需刷新 | 在飞书里发「今天的新闻是什么」「发新闻」等，即时抓取并推送最新 Top-N |
| 连续问答 | 可追问某条新闻（如「解释第一条」），结合摘要与对话历史回答 |
| 滚动 Top-N | 候选池为近 24 小时文章，每次按重要性重排，只保留约 10 条；允许旧闻仍重要时再次出现 |
| 中英混合 | 中文科技媒体 + 英文媒体/大厂博客；英文标题由 LLM 译为中文展示 |
| 默认无论文 | `DAILY_PAPER_N=0`，arXiv 等论文源不进入日常新闻榜 |

---

## 核心技术

### 技术栈

| 层级 | 技术 | 作用 |
| --- | --- | --- |
| 消息通道 | 飞书开放平台 + `lark-oapi` 长连接（WebSocket） | 主动推送卡片、双向收消息，免公网回调 |
| LLM | DeepSeek（OpenAI 兼容 API） | 重要性排序、中文摘要/标题翻译、问答、速览导语 |
| 新闻源 | RSS（`feedparser` + `httpx`，失败时 `curl` 兜底） | 多源抓取、关键词粗滤、去重入库 |
| 存储 | SQLite | 文章、摘要、digest 批次/名次、对话历史、KV 配置 |
| 调度 | APScheduler | 每日定时触发流水线 |
| 保活 | macOS `launchd` / Linux `systemd` / Docker | 登录自启、崩溃重启 |

### 端到端流程

```
RSS 多源 ──► 抓取/去重/入库 ──► 近 24h 候选池
                                    │
                    LLM 按重要性精选 Top-N + 中文摘要/标题
                                    │
                                    ▼
                            SQLite（digest_batch / digest_rank）
                                    │
              ┌─────────────────────┴─────────────────────┐
              │                                           │
      每日定时 / 对话框「发新闻」                    飞书长连接收消息
              │                                           │
              ▼                                           ▼
        交互卡片推送  ──────────►  飞书机器人  ◄────── 追问 / 第 N 条
              │                                           │
              └────────── 更新提示（有 N 条更新 / 未发现新内容）
                                                          │
                                              确定性名次解析 + LLM 问答
```

### 关键设计（与代码对应）

1. **滚动 Top-N**（`app/pipeline.py`）  
   候选来自近 1 天全部文章（`articles_since`），不是「从未推送过」；每次与上一批榜单合并后交给 LLM 重排，只保留 `DAILY_TOP_N` 条。内容有变化才推新卡；对话框触发时即使无变化也会重发当前榜单并标注「未发现更重要的新内容」。

2. **中英均衡排序**（`app/news/summarizer.py`）  
   Prompt 要求兼顾国内外来源，避免中文源因更新更频繁而完全挤掉重要英文资讯。

3. **对话路径分流**（`app/feishu/listener.py`）  
   - 泛问新闻 → 后台跑流水线，有更新则推新卡，无更新则重发当前卡  
   - 「第 N 条」→ `app/qa/service.py` 按 `digest_rank` 确定性取文，再交给 LLM 解释  
   - 其它追问 → 新闻库检索 + 多轮历史 → LLM 回答（卡片 Markdown）

4. **卡片统一出口**（`app/feishu/cards.py`）  
   定时推送与问答回复均走交互卡片，保证标题链接、加粗等 Markdown 正常渲染。

---

## 目录结构

```
AgentNews/
├── app/
│   ├── main.py              # 入口：初始化 DB、可选立刻推送、调度器、长连接
│   ├── config.py            # .env 配置
│   ├── pipeline.py          # 抓取 → 排序摘要 → 推送
│   ├── scheduler.py         # 每日定时
│   ├── llm.py               # DeepSeek 封装
│   ├── store.py             # SQLite
│   ├── news/
│   │   ├── sources.py       # RSS 源列表
│   │   ├── fetcher.py       # 抓取与去重
│   │   └── summarizer.py    # LLM 排序 / 摘要 / 导语
│   ├── feishu/
│   │   ├── listener.py      # 长连接与消息分发
│   │   ├── client.py        # 发消息（含网络重试）
│   │   └── cards.py         # 卡片模板
│   └── qa/service.py        # 问答与名次解析
├── deploy/                  # launchd / systemd / caffeinate 配置
├── scripts/                 # setup、macOS 安装脚本
├── docker-compose.yml
├── Dockerfile
├── .env.example
└── requirements.txt
```

---

## 复现步骤

### 1. 创建飞书自建应用

1. 打开 [飞书开放平台 · 开发者后台](https://open.feishu.cn/app)，登录（无团队时可创建个人团队）。
2. 「创建企业自建应用」→ 记下 **App ID**、**App Secret**。
3. 「应用功能」→ 添加 **机器人**。
4. 「权限管理」开通（个人自建一般可直接通过）：
   - `im:message:send_as_bot`
   - `im:message`
   - `im:message.p2p_msg:readonly`（单聊收消息，缺了会导致对话框发不出消息）
5. 「版本管理与发布」→ 创建版本 → 发布并自审通过。
6. 在飞书里搜索应用名，添加为机器人好友。
7. 「事件与回调」：先完成本地长连接启动（见第 3 步），再改为 **使用长连接接收事件**，订阅 `im.message.receive_v1`。保存时本地进程必须在线。

### 2. 本地环境

依赖：Python 3.10+（推荐 3.11）。

```bash
cd AgentNews
./scripts/setup.sh          # 创建 .venv、安装依赖、生成 .env
```

编辑 `.env`，至少填写：

```bash
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=xxx
DEEPSEEK_API_KEY=sk-xxx     # https://platform.deepseek.com
DAILY_PUSH_TIME=09:00       # 按需修改，本地时区
DAILY_TOP_N=10
DAILY_PAPER_N=0
```

`OWNER_OPEN_ID` 可留空：首次给你发消息时会自动绑定并写入数据库。

### 3. 跑通长连接（绑定 open_id）

```bash
./.venv/bin/python -m app.main
```

日志出现 `connected to wss://...` 后：

1. 回到飞书后台，切到「长连接接收事件」并保存。
2. 在飞书给机器人发「你好」。
3. 日志出现 `已自动绑定 OWNER_OPEN_ID = ou_xxxx`，飞书收到欢迎语。
4. （可选）把 `ou_xxxx` 写入 `.env` 的 `OWNER_OPEN_ID`。

按 `Ctrl+C` 可停止前台进程。

### 4. 手动测一次流水线

```bash
# 只抓取+摘要，不发送
./.venv/bin/python -m app.main --push-now --dry-run --no-listen

# 抓取+摘要+真实推送卡片（需已绑定 OWNER_OPEN_ID）
./.venv/bin/python -m app.main --push-now --no-listen
```

飞书收到类似「🗞️ YYYY-MM-DD AI新闻速览」的卡片即表示推送链路打通。

### 5. 日常对话自测

前台或服务常驻运行后，在飞书可试：

- 「今天的新闻是什么」/「发新闻」→ 实时抓取（约 20–40 秒），推送或重发 Top-N 卡片  
- 「解释第一条新闻」→ 应对应当前卡片第 1 条  
- 其它追问 → 基于新闻库与历史连续回答  

---

## 长期挂机部署

飞书长连接不依赖公网入口，机器保持开机联网即可。

### 方式 A：macOS launchd（本机推荐）

```bash
./scripts/install_macos_service.sh
```

常用命令：

```bash
launchctl print gui/$(id -u)/com.agentnews.bot   # 状态
tail -f data/agentnews.out.log                   # 日志
launchctl kickstart -k gui/$(id -u)/com.agentnews.bot   # 改代码/.env 后重启
launchctl bootout gui/$(id -u)/com.agentnews.bot        # 停止卸载
```

**合盖 / 防睡眠（可选，仅 macOS）：**

笔记本合盖会触发系统睡眠，进程（含 Docker 虚拟机）都会暂停。若需合盖仍收新闻：

```bash
# 1）阻止空闲睡眠（登录自启）
./scripts/install_macos_caffeinate.sh

# 2）禁用合盖睡眠（需本机终端输入密码）
sudo pmset -a disablesleep 1

# 恢复合盖可睡眠
sudo pmset -a disablesleep 0
```

注意：`disablesleep` 开启后合盖仍会继续运转，**保持插电、通风良好，勿塞入背包**，以免过热或耗尽电量硬关机。

### 方式 B：Linux systemd（云主机 / 常开 Linux）

```bash
# 项目放到如 /opt/agentnews，完成 setup.sh + .env
# 按实际路径改 deploy/agentnews.service 中 WorkingDirectory / ExecStart / EnvironmentFile
sudo cp deploy/agentnews.service /etc/systemd/system/agentnews.service
sudo systemctl daemon-reload
sudo systemctl enable --now agentnews
sudo systemctl status agentnews
journalctl -u agentnews -f
```

### 方式 C：Docker

```bash
docker compose up -d --build
docker compose logs -f
```

数据目录挂载为 `./data`，改 `.env` 后重建/重启容器生效。

> 说明：Docker / systemd 只能保活进程，**不能替代** macOS 上的防合盖睡眠设置；合盖睡眠是主机电源行为。

---

## 配置项（`.env`）

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书应用凭证 | 必填 |
| `OWNER_OPEN_ID` | 推送目标 open_id | 可留空，首次对话自动绑定 |
| `DEEPSEEK_API_KEY` | DeepSeek Key | 必填 |
| `DEEPSEEK_BASE_URL` | API 地址 | `https://api.deepseek.com` |
| `DEEPSEEK_MODEL` | 模型名 | `deepseek-chat` |
| `DAILY_PUSH_TIME` | 每日推送 `HH:MM`（本机时区） | `08:00` |
| `DAILY_TOP_N` | 每日新闻条数 | `10` |
| `DAILY_PAPER_N` | 论文栏条数（0=不推论文） | `0` |
| `QA_RECENT_DAYS` | 问答检索最近天数 | `3` |
| `QA_HISTORY_TURNS` | 携带历史轮数 | `6` |
| `DATABASE_PATH` | SQLite 路径 | `./data/agentnews.db` |

修改推送时间示例：

```bash
# 编辑 .env 中 DAILY_PUSH_TIME=09:00 后重启服务
launchctl kickstart -k gui/$(id -u)/com.agentnews.bot   # macOS
# 或 systemctl restart agentnews / docker compose restart
```

---

## 自定义新闻源

编辑 `app/news/sources.py` 的 `SOURCES`：

- `category`：`news` 进新闻榜；`paper` 进论文栏（受 `DAILY_PAPER_N` 控制）
- `weight`：粗筛进候选池的优先级；最终排序由 LLM 决定
- `keyword_filter=True`：综合源用 `AI_KEYWORDS` 过滤非 AI 内容

当前默认含量子位、36氪、雷锋网、钛媒体、TechCrunch / VentureBeat / The Verge / MIT TR、NYT Technology、OpenAI / Google AI / DeepMind 博客、HN、arXiv cs.AI（论文）等。部分国内 RSS 不稳定，抓取失败会打 WARNING 并走兜底，不影响其它源。

---

## 常见问题

| 现象 | 排查 |
| --- | --- |
| 长连接连不上 | 检查 App ID/Secret、应用已发布、已开机器人能力 |
| 飞书发消息无回复 | 确认长连接事件订阅已保存；权限含 `im:message.p2p_msg:readonly` |
| 收不到定时推送 | 确认 `OWNER_OPEN_ID` 已绑定、进程在跑、机器未睡眠/关机 |
| 合盖后收不到消息 | macOS 需 `caffeinate` + `disablesleep`，或改用常开 Linux/云主机 |
| 某 RSS 总失败 | 在机器上 `curl -I <url>` 测可达性；长期不可用则从 `sources.py` 移除 |
| 改 `.env` 不生效 | 重启对应服务（launchd kickstart / systemctl / docker restart） |
| 问「第 N 条」对不上 | 以最近一次推送卡片为准；名次存在 `digest_rank`，勿依赖过期聊天记忆 |

---

## 许可证

仅供个人学习与自用。飞书、DeepSeek、各新闻源请遵守其服务条款与版权要求。
