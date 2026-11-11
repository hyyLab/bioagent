# Windows 11 原生运行与迁移指南

本项目从设计上就是跨平台的：全程使用 `pathlib`、无 Bash 脚本依赖、`subprocess` 一律 `shell=False`、存储目录可配置、无 Linux 专用系统调用。**迁移不需要 WSL2、Docker Desktop、Linux 虚拟机或 Conda。**

## 1. 环境安装

### 1.1 Python 3.12+

1. 从 https://www.python.org/downloads/windows/ 下载 Python 3.12 或更新版本。
2. 安装时勾选 **Add python.exe to PATH**。
3. 验证（PowerShell）：

```powershell
python --version    # 需要 >= 3.12（PyDESeq2 0.5.x 的硬性要求）
```

> PyDESeq2 官方要求 Python ≥ 3.12。如果你的机器只有 3.11，请安装新版本解释器后重建虚拟环境；**不要**通过 Conda 绕过。

### 1.2 Node.js LTS

1. 从 https://nodejs.org/ 下载 LTS 安装包（20/22 均可）。
2. 验证：

```powershell
node --version; npm --version
```

## 2. 获取代码与依赖

```powershell
git clone https://github.com/hyyLab/bioagent.git
cd bioagent\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

> 若 PowerShell 报“禁止运行脚本”：以管理员执行一次
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`。

## 3. 配置

```powershell
copy ..\.env.example ..\.env
notepad ..\.env
```

必填/常用项：

```ini
STORAGE_ROOT=D:\bioagent-data\storage     # 建议绝对路径
DATABASE_URL=sqlite:///./storage/app.db   # 默认 SQLite；MySQL: mysql+pymysql://user:pwd@host/db

LLM_PROVIDER=openai                       # openai | zai | none
LLM_BASE_URL=https://api.openai.com/v1    # 任意 OpenAI 兼容端点
LLM_API_KEY=sk-...
LLM_MODEL=gpt-4o-mini

GALAXY_URL=
GALAXY_API_KEY=
GALAXY_WORKFLOW_ID=

NCBI_EMAIL=you@example.org                # NCBI 礼貌池要求
NCBI_API_KEY=
```

API Key 只保存在 `.env`，代码与日志永不输出明文（自动脱敏为 `sk-1...xyz` 形式）。

## 4. 启动

### 后端（PowerShell 窗口 1）

```powershell
cd bioagent\backend
.\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### 前端（PowerShell 窗口 2，开发模式）

```powershell
cd bioagent\frontend
npm install
npm run dev        # http://localhost:5173
```

### 一体化运行（可选）

```powershell
cd bioagent\frontend
npm run build      # 生成 dist\
# 重启后端后直接访问 http://127.0.0.1:8000/ （FastAPI 自动托管 dist）
```

## 5. 数据存储目录调整

- `.env` 中 `STORAGE_ROOT` 设为任意本地目录（绝对路径最稳妥）。目录结构（datasets/tasks/…）由代码自动创建。
- 所有文件访问经过 `safe_join` 防路径穿越；数据库只存相对路径，迁移目录后无需改库。

## 6. SQLite / 数据库迁移

- 换机器：直接拷贝 `storage\app.db` + `storage\checkpoints.sqlite`（LangGraph checkpoint）到新 `STORAGE_ROOT`。
- 切换 MySQL：`pip install pymysql cryptography`，然后 `DATABASE_URL=mysql+pymysql://user:pwd@host:3306/bioagent?charset=utf8mb4`，首次启动自动建表。

## 7. 外部服务检查方法

| 服务 | 检查方式 | 预期 |
|---|---|---|
| 后端 | 浏览器打开 `http://127.0.0.1:8000/api/health` | `"status": "ok"` |
| LLM | health 中 `llm_mode` | `llm:openai` / `llm:zai` / `deterministic` |
| Galaxy | health 中 `galaxy_configured`；任务中 WorkflowExecutionAgent 调用 `check_galaxy_connection` | `true` / `"status": "ok"` |
| PubMed | 任意任务进入文献阶段，或 `python -c "from app.services.pubmed_service import search_pubmed; print(search_pubmed('TP53', retmax=1))"`（在 backend 目录、激活 venv） | 返回真实 PMID |
| g:Profiler / Reactome | 任务执行富集阶段，观察 Agent Trace 中工具 Observation | `status: ok` |

## 8. Windows 特有说明

- PDF 报告中文字体：自动按顺序尝试 微软雅黑(`msyh.ttc`)、黑体(`simhei.ttf`)，无需安装额外字体。
- 所有示例命令均可在 PowerShell 直接运行；项目没有任何 `.sh` 依赖。
- 防火墙首次运行 uvicorn 时选择“允许专用网络”。
- 长路径：建议项目放在短路径（如 `D:\bioagent`），避免超过 260 字符限制。

## 9. 常见问题

| 现象 | 处理 |
|---|---|
| `python` 找不到 | 重新安装并勾选 Add to PATH，或使用 `py -3.12` |
| pip 安装 pydeseq2 失败 | 确认 Python ≥ 3.12；升级 pip：`python -m pip install -U pip` |
| 前端 5173 打不开但后端正常 | 确认第二个 PowerShell 在 frontend 目录且 `npm install` 完成 |
| Galaxy 任务显示 CONFIG_REQUIRED | 属预期行为（未配置 Galaxy），填写 GALAXY_* 配置后新建任务 |
| 任务卡在等待确认 | 这是 Human-in-the-loop 设计，在 Workspace 左侧/「方案确认」标签确认即可 |
