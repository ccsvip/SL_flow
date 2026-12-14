# SL Flow

A modern, ZenTao-inspired project & task management platform.

## Stack

- **Backend**: FastAPI + SQLAlchemy 2.0 (async) + PostgreSQL 16 + Alembic + JWT
- **Frontend**: React 18 + TypeScript + Vite + Ant Design 5 + Zustand + TanStack Query + ECharts
- **Infra**: Docker Compose + Nginx

## Features

- JWT authentication, password change, seeded admin from `DEFAULT_ADMIN_USERNAME` / `DEFAULT_ADMIN_PASSWORD` env vars (strong password required on first boot)
- Roles: `admin` and `user`. Admin can create/manage users; users see same features minus user management.
- Projects, Stories (requirements), Tasks, Bugs - full CRUD with comments.
- Multi-file uploads (images & videos), preview & lightbox.
- Dashboard with ECharts visualizations (status pies, trend lines, kanban heatmaps).
- Light / Dark / Auto theme switching.
- Built-in version detection & one-click hot update (git pull + service restart).
- Confirm dialogs on destructive actions, optimistic UI, toast feedback.

## Quick Start

```bash
# 1. Create .env from the example
cp .env.example .env

# 2. Generate a strong JWT secret (the backend refuses to boot without one)
#    Replace the SECRET_KEY=replace-me-* line in .env with the output of:
python -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(48))"

# 3. Set HOST_REPO_PATH in .env to the ABSOLUTE host path of this repo,
#    e.g. /srv/slflow on Linux, or C:\code\mine\SL_flow on Windows.
#    This is required for the hot-update feature to mount the right source
#    when it spawns the updater sibling container.

# 4. Boot the stack
docker compose up -d --build
```

Then open http://localhost:8080 and log in with the admin account you set in `.env` (`DEFAULT_ADMIN_USERNAME` / `DEFAULT_ADMIN_PASSWORD`).

> **Windows PowerShell users:** the `>` redirection writes UTF-16 LE which
> can confuse some shells. Either use git-bash / WSL for the secret-generation
> step, or run it inside the container after the first build:
> `docker compose run --rm backend python -c "import secrets; print(secrets.token_urlsafe(48))"`

## Hot Update

The backend container mounts the host docker socket (`/var/run/docker.sock`) and
the project directory (`./` → `/workspace`). Clicking **「立即应用更新」** in
the UI triggers:

1. If the working tree has uncommitted changes (manual sysadmin tweaks,
   stale lockfiles, etc.) the backend runs `git stash push -u -m
   slflow-pre-update-{ts}` first so the pull doesn't fail with "your local
   changes would be overwritten". The stash is left as a recoverable safety
   net (`git stash list` / `git stash apply`) and is NOT auto-popped.
2. `git pull --ff-only` inside the backend container against `/workspace`.
3. Spawn of a sibling container `slflow-updater` (image `docker:27.5.1-cli`)
   that owns the orchestration. The sibling is given the **host** repo path
   (from `HOST_REPO_PATH`) and the original `COMPOSE_PROJECT_NAME` so its
   compose commands target the same running stack.
4. The sibling runs `docker compose build` FIRST. If the build fails, the
   running containers stay up untouched and the failure is logged to
   `.last_update.log`. Only when the build succeeds does the sibling run
   `docker compose up -d --remove-orphans` to swap in the new images, then
   poll `/api/healthz` for up to 120s and log the result.

Disable by setting `ENABLE_HOT_RELOAD=false`.

### Recovering from a stuck update

If a hot update fails (502 errors, backend restart loop, "another update is
in progress" forever), SSH to the host. You have three paths.

**Path A — diagnose first, no containers touched:**

```bash
cd /root/workspace/SL_flow
git fetch origin && git checkout feat/avatar-and-attachment-indicator   # or whichever branch carries the fix
sudo bash scripts/recover.sh --diagnose
```

`--diagnose` is read-only: it prints `git status`, lock state, `docker
compose ps`, the last 100 lines of backend logs, the last 40 of frontend
logs, the hot-update log tail, and disk usage. Paste the output to whoever
is helping you debug. **No container is touched.**

**Path B — full recovery rebuild:**

```bash
cd /root/workspace/SL_flow
git fetch origin && git checkout feat/avatar-and-attachment-indicator
sudo bash scripts/recover.sh
```

Clears stale locks + orphan updater containers, pre-pulls the
`docker:27.5.1-cli` sibling image, rebuilds backend and frontend in place
(database keeps running), waits for `/api/healthz` to return 200 (probed
via `docker exec` so it works regardless of custom `BACKEND_PORT`), prints
diagnostic logs if it doesn't. The running stack stays alive while the
rebuild happens; only on a successful build does it swap containers.

**Path C — no-script fallback (if you can't fetch the new code):**

If the host has no network access to GitHub, or the branch with
`scripts/recover.sh` isn't checked out yet, run this directly:

```bash
cd /root/workspace/SL_flow
rm -f .update.lock                              # release stuck hot-update lock
docker rm -f slflow-updater 2>/dev/null         # kill any orphan sibling
git stash push -u -m manual-recovery 2>/dev/null # safety-stash dirty edits
git pull --ff-only                              # pick up latest code
docker compose build                            # rebuild images
docker compose up -d --remove-orphans           # swap in new containers
docker compose logs backend --tail=80           # paste this if still broken
```

Same logical effect as `recover.sh`, just typed by hand.

## MCP 接入（Agent 控制）

SL Flow 提供 ShowDoc 式的远程 MCP 服务：AI Agent（Claude Code、Cursor
等）通过 Streamable HTTP 连接后，可以直接读写项目、需求、任务、缺陷、
备忘录和评论，客户端零安装。

- **端点**：`POST https://isxm.cn/api/mcp`（自托管时为
  `{你的域名}/api/mcp`，经前端 Nginx 的 `/api/` 代理转发到后端）
- **鉴权**：两种方式并存——OAuth 登录授权（推荐，见下）或个人
  Token。在「个人设置 → MCP 接入（Agent 控制）」中添加 Token
  （每人最多 10 个），明文只显示一次，数据库只存 SHA-256 哈希。
  请求头：`Authorization: Bearer slf_...`
- **权限**：工具以 Token 所属用户的身份和权限执行，写操作记录审计
  日志并触发站内通知，与网页端一致。
- **管理**：设置页可随时**作废** Token（立即失效、不可撤销），或
  **重置** Token（一键作废旧 Token 并以相同名称生成新 Token，Agent
  需更新配置）。

### OAuth 登录授权（Claude.ai / Claude Code 等自动发现）

支持 OAuth 的 MCP 客户端只需填写端点 URL，无需手动创建 Token：
客户端会从 401 响应的 `WWW-Authenticate` 头发现授权服务器
（`/.well-known/oauth-protected-resource` →
`/.well-known/oauth-authorization-server`），自动动态注册
（`/oauth/register`），然后打开浏览器让你登录 SL Flow 并确认授权
（授权码 + PKCE S256）。例如 Claude Code：

```bash
claude mcp add --transport http sl-flow https://isxm.cn/api/mcp
```

首次连接时按提示在浏览器完成登录授权即可。签发的 access token
是普通的 MCP Token（名称为 `OAuth: <客户端名>`），会出现在设置页
列表中，可随时作废；refresh token 30 天有效并在每次刷新时轮换，
旧 access token 同步吊销。不支持 OAuth 的客户端继续使用上面的
个人 Token 方式。

### Claude Code 配置（.mcp.json，个人 Token 方式）

```json
{
  "mcpServers": {
    "sl-flow": {
      "type": "http",
      "url": "https://isxm.cn/api/mcp",
      "headers": {
        "Authorization": "Bearer slf_你的Token"
      }
    }
  }
}
```

### Cursor 配置（.cursor/mcp.json）

```json
{
  "mcpServers": {
    "sl-flow": {
      "url": "https://isxm.cn/api/mcp",
      "headers": {
        "Authorization": "Bearer slf_你的Token"
      }
    }
  }
}
```

### 工具清单（共 32 个）

- 概览与用户：`get_overview`、`list_users`（只读）
- 项目：`list_projects`、`get_project`、`create_project`、
  `update_project`、`delete_project`
- 需求：`list_stories`、`get_story`、`create_story`、
  `update_story`、`delete_story`
- 任务：`list_tasks`、`get_task`、`create_task`、`update_task`、
  `delete_task`
- 缺陷：`list_bugs`、`get_bug`、`create_bug`、`update_bug`、
  `delete_bug`
- 备忘录（仅自己的）：`list_memos`、`get_memo`、`create_memo`、
  `update_memo`、`delete_memo`
- 评论：`list_comments`、`add_comment`
- 通知与审计：`list_notifications`、`list_audit_logs`
- 跨模块搜索：`search`（项目/需求/任务/缺陷/备忘录，每类最多 20 条）

删除类工具必须传 `confirm=true` 才会执行。明确不暴露：密钥库
（api-keys）、数据库备份、用户管理写操作、AI 设置、附件上传。

## Default Ports

- Frontend: http://localhost:8080
- Backend API: http://localhost:8000 (proxied at `/api` via the frontend Nginx)
- PostgreSQL: localhost:5432
