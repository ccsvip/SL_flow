"""ShowDoc-style MCP endpoint for SL Flow.

Remote Streamable HTTP MCP server, stateless mode, hand-written
JSON-RPC 2.0 (no extra dependencies). Clients authenticate with a
personal token (``Authorization: Bearer slf_...``) created on the
settings page; every tool then runs as that user by calling the
existing route handlers directly, so permissions, audit logging and
notifications behave exactly like the web UI.

Deliberately NOT exposed: the api-keys vault, db backups, user
management writes, AI settings and attachment uploads.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import (
    audit_logs as audit_logs_routes,
)
from app.api.routes import (
    bugs as bugs_routes,
)
from app.api.routes import (
    comments as comments_routes,
)
from app.api.routes import (
    dashboard as dashboard_routes,
)
from app.api.routes import (
    memos as memos_routes,
)
from app.api.routes import (
    notifications as notifications_routes,
)
from app.api.routes import (
    projects as projects_routes,
)
from app.api.routes import (
    stories as stories_routes,
)
from app.api.routes import (
    tasks as tasks_routes,
)
from app.api.routes import (
    users as users_routes,
)
from app.core.db import AsyncSessionLocal
from app.core.origin import request_origin
from app.models.audit_log import AuditAction, AuditTargetType
from app.models.bug import BugPriority, BugSeverity, BugStatus
from app.models.comment import CommentTargetType
from app.models.mcp_token import MCPToken
from app.models.project import ProjectStatus
from app.models.story import StoryPriority, StoryStatus
from app.models.task import TaskPriority, TaskStatus
from app.models.user import User
from app.schemas.bug import BugCreate, BugUpdate
from app.schemas.comment import CommentCreate
from app.schemas.memo import MemoCreate, MemoUpdate
from app.schemas.project import ProjectCreate, ProjectUpdate
from app.schemas.story import StoryCreate, StoryUpdate
from app.schemas.task import TaskCreate, TaskUpdate

logger = logging.getLogger("slflow.mcp")

SERVER_INFO = {"name": "sl-flow", "version": "1.0.0"}
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
INSTRUCTIONS = (
    "SL Flow 项目管理系统 MCP。所有工具以 Token 所属用户的身份和权限执行，"
    "写操作会记录审计日志并触发站内通知。可管理项目、需求、任务、缺陷、"
    "备忘录和评论，查看通知与审计日志，并可用 search 跨模块搜索。"
    "删除类工具必须传 confirm=true 才会执行。"
    "不提供密钥库、数据库备份、用户管理、AI 设置和附件上传功能。"
)


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

async def _authenticate(request: Request, db: AsyncSession) -> Optional[User]:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.startswith("slf_"):
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    row = (
        await db.execute(
            select(MCPToken).where(
                MCPToken.token_hash == token_hash,
                MCPToken.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    user = row.user
    if user is None or not user.is_active:
        return None
    now = datetime.now(timezone.utc)
    if row.expires_at is not None:
        expires = row.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= now:
            return None
    last = row.last_used_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if last is None or now - last > timedelta(minutes=5):
        row.last_used_at = now
        await db.commit()
    return user


# --------------------------------------------------------------------------
# Tool plumbing
# --------------------------------------------------------------------------

@dataclass
class ToolContext:
    db: AsyncSession
    user: User
    request: Request


ToolHandler = Callable[[ToolContext, dict[str, Any]], Awaitable[Any]]


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler


def _serialize(payload: Any) -> Any:
    if isinstance(payload, BaseModel):
        return payload.model_dump(mode="json")
    if isinstance(payload, (list, tuple)):
        return [_serialize(item) for item in payload]
    if isinstance(payload, dict):
        return {key: _serialize(value) for key, value in payload.items()}
    return payload


def _build_payload(schema_cls: type[BaseModel], args: dict[str, Any]) -> BaseModel:
    """Construct a Create/Update schema from tool arguments.

    Only schema fields are taken; for Update schemas this preserves
    exclude_unset semantics because absent arguments stay unset.
    """
    fields = {k: v for k, v in args.items() if k in schema_cls.model_fields}
    return schema_cls(**fields)


def _require_id(args: dict[str, Any], *keys: str) -> int:
    # Accept both the documented "id" and the "<entity>_id" spelling agents
    # often guess (e.g. task_id), so a naming guess is not a hard failure.
    for key in keys or ("id",):
        value = args.get(key)
        if value is not None:
            return int(value)
    raise ValueError(f"缺少必填参数 {keys[0] if keys else 'id'}")


def _enum_prop(enum_cls: Any, description: str) -> dict[str, Any]:
    return {
        "type": "string",
        "enum": [member.value for member in enum_cls],
        "description": description,
    }


def _str_prop(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _int_prop(description: str) -> dict[str, Any]:
    return {"type": "integer", "description": description}


def _num_prop(description: str) -> dict[str, Any]:
    return {"type": "number", "description": description}


def _bool_prop(description: str) -> dict[str, Any]:
    return {"type": "boolean", "description": description}


def _date_prop(description: str) -> dict[str, Any]:
    return {"type": "string", "format": "date", "description": description}


def _schema(
    properties: dict[str, Any], required: Optional[list[str]] = None
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


_ID_PROP = _int_prop("记录 ID")
_CONFIRM_PROP = _bool_prop("必须为 true 才会真正执行删除，防止误删")


# --------------------------------------------------------------------------
# Tool handlers (thin adapters over the existing route handlers)
# --------------------------------------------------------------------------

async def _get_overview(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await dashboard_routes.overview(db=ctx.db, user=ctx.user)


async def _list_users(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await users_routes.list_users(db=ctx.db, _=ctx.user)


def _crud_tools(
    *,
    entity: str,
    list_name: str,
    label: str,
    list_handler: ToolHandler,
    list_props: dict[str, Any],
    get_fn: Callable[..., Awaitable[Any]],
    create_fn: Callable[..., Awaitable[Any]],
    update_fn: Callable[..., Awaitable[Any]],
    delete_fn: Callable[..., Awaitable[Any]],
    create_schema: type[BaseModel],
    update_schema: type[BaseModel],
    create_props: dict[str, Any],
    create_required: list[str],
    update_props: dict[str, Any],
    with_request: bool = True,
    delete_note: str = "",
) -> list[Tool]:
    """Build list/get/create/update/delete tools for one entity.

    Route handler shapes adapted here:
    - get:    fn(<entity>_id, db, user)
    - create: fn(payload, db, user[, request])
    - update: fn(<entity>_id, payload, db, user[, request])
    - delete: fn(<entity>_id, db, user[, request]) -> None (204)
    Memos omit ``request`` (no audit/notify), hence ``with_request``.
    """
    id_key = f"{entity}_id"

    async def _get(ctx: ToolContext, args: dict[str, Any]) -> Any:
        return await get_fn(_require_id(args, "id", id_key), db=ctx.db, user=ctx.user) \
            if entity == "memo" else await get_fn(
                _require_id(args, "id", id_key), db=ctx.db, _=ctx.user
            )

    async def _create(ctx: ToolContext, args: dict[str, Any]) -> Any:
        payload = _build_payload(create_schema, args)
        if with_request:
            return await create_fn(
                payload=payload, db=ctx.db, user=ctx.user, request=ctx.request
            )
        return await create_fn(payload=payload, db=ctx.db, user=ctx.user)

    async def _update(ctx: ToolContext, args: dict[str, Any]) -> Any:
        payload = _build_payload(update_schema, args)
        if with_request:
            return await update_fn(
                _require_id(args, "id", id_key),
                payload=payload,
                db=ctx.db,
                user=ctx.user,
                request=ctx.request,
            )
        return await update_fn(
            _require_id(args, "id", id_key), payload=payload, db=ctx.db, user=ctx.user
        )

    async def _delete(ctx: ToolContext, args: dict[str, Any]) -> Any:
        record_id = _require_id(args, "id", id_key)
        if with_request:
            await delete_fn(
                record_id, db=ctx.db, user=ctx.user, request=ctx.request
            )
        else:
            await delete_fn(record_id, db=ctx.db, user=ctx.user)
        return {"deleted": True, id_key: record_id}

    return [
        Tool(
            name=list_name,
            description=f"列出{label}，可按参数过滤。",
            input_schema=_schema(list_props),
            handler=list_handler,
        ),
        Tool(
            name=f"get_{entity}",
            description=f"按 id 获取单个{label}详情。",
            input_schema=_schema({"id": _ID_PROP}, ["id"]),
            handler=_get,
        ),
        Tool(
            name=f"create_{entity}",
            description=f"新建{label}。",
            input_schema=_schema(create_props, create_required),
            handler=_create,
        ),
        Tool(
            name=f"update_{entity}",
            description=f"更新{label}，只传需要修改的字段（未传字段保持不变）。",
            input_schema=_schema({"id": _ID_PROP, **update_props}, ["id"]),
            handler=_update,
        ),
        Tool(
            name=f"delete_{entity}",
            description=(
                f"删除{label}，不可恢复。必须传 confirm=true。{delete_note}"
            ),
            input_schema=_schema(
                {"id": _ID_PROP, "confirm": _CONFIRM_PROP}, ["id", "confirm"]
            ),
            handler=_delete,
        ),
    ]


async def _list_projects(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await projects_routes.list_projects(
        db=ctx.db,
        _=ctx.user,
        q=args.get("q"),
        status_filter=args.get("status"),
    )


async def _list_stories(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await stories_routes.list_stories(
        db=ctx.db,
        _=ctx.user,
        project_id=args.get("project_id"),
        status_filter=args.get("status"),
        assignee_id=args.get("assignee_id"),
        q=args.get("q"),
    )


async def _list_tasks(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await tasks_routes.list_tasks(
        db=ctx.db,
        _=ctx.user,
        project_id=args.get("project_id"),
        story_id=args.get("story_id"),
        status_filter=args.get("status"),
        assignee_id=args.get("assignee_id"),
        q=args.get("q"),
    )


async def _list_bugs(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await bugs_routes.list_bugs(
        db=ctx.db,
        _=ctx.user,
        project_id=args.get("project_id"),
        status_filter=args.get("status"),
        severity=args.get("severity"),
        assignee_id=args.get("assignee_id"),
        q=args.get("q"),
    )


async def _list_memos(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await memos_routes.list_memos(
        db=ctx.db,
        user=ctx.user,
        q=args.get("q"),
        category=args.get("category"),
    )


async def _list_comments(ctx: ToolContext, args: dict[str, Any]) -> Any:
    target_type = args.get("target_type")
    if target_type is None:
        raise ValueError("缺少必填参数 target_type")
    return await comments_routes.list_comments(
        db=ctx.db,
        _=ctx.user,
        target_type=CommentTargetType(target_type),
        target_id=_require_id(args, "target_id"),
    )


async def _add_comment(ctx: ToolContext, args: dict[str, Any]) -> Any:
    payload = _build_payload(CommentCreate, args)
    return await comments_routes.create_comment(
        payload=payload, db=ctx.db, user=ctx.user, request=ctx.request
    )


def _clamp_limit(args: dict[str, Any], default: int = 20) -> int:
    try:
        limit = int(args.get("limit", default))
    except (TypeError, ValueError):
        raise ValueError("limit 必须是整数")
    return max(1, min(limit, 100))


async def _list_notifications(ctx: ToolContext, args: dict[str, Any]) -> Any:
    return await notifications_routes.list_notifications(
        db=ctx.db,
        user=ctx.user,
        page=1,
        page_size=_clamp_limit(args),
        unread_only=bool(args.get("unread_only", False)),
    )


async def _list_audit_logs(ctx: ToolContext, args: dict[str, Any]) -> Any:
    action = args.get("action")
    target_type = args.get("target_type")
    return await audit_logs_routes.list_audit_logs(
        db=ctx.db,
        user=ctx.user,
        action=AuditAction(action) if action else None,
        target_type=AuditTargetType(target_type) if target_type else None,
        actor_id=args.get("actor_id"),
        q=args.get("q"),
        start=None,
        end=None,
        page=1,
        page_size=_clamp_limit(args),
    )


async def _search(ctx: ToolContext, args: dict[str, Any]) -> Any:
    q = (args.get("q") or "").strip()
    if not q:
        raise ValueError("缺少必填参数 q")
    projects = await _list_projects(ctx, {"q": q})
    stories = await _list_stories(ctx, {"q": q})
    tasks = await _list_tasks(ctx, {"q": q})
    bugs = await _list_bugs(ctx, {"q": q})
    memos = await _list_memos(ctx, {"q": q})
    return {
        "projects": _serialize(projects)[:20],
        "stories": _serialize(stories)[:20],
        "tasks": _serialize(tasks)[:20],
        "bugs": _serialize(bugs)[:20],
        "memos": _serialize(memos)[:20],
    }


# --------------------------------------------------------------------------
# Tool registry
# --------------------------------------------------------------------------

_PROJECT_PROPS: dict[str, Any] = {
    "code": _str_prop("项目编号，字母/数字/下划线/连字符，全局唯一（创建后不可改）"),
    "name": _str_prop("项目名称"),
    "description": _str_prop("项目描述"),
    "status": _enum_prop(
        ProjectStatus,
        "项目状态：planning=规划中，active=进行中，on_hold=已挂起，"
        "completed=已完成，archived=已归档",
    ),
    "color": _str_prop("主题色，如 #1677ff"),
    "start_date": _date_prop("开始日期 YYYY-MM-DD"),
    "end_date": _date_prop("结束日期 YYYY-MM-DD"),
}
_PROJECT_UPDATE_PROPS = {
    k: v for k, v in _PROJECT_PROPS.items() if k != "code"
} | {"owner_id": _int_prop("负责人用户 ID（见 list_users）")}

_STORY_PROPS: dict[str, Any] = {
    "title": _str_prop("需求标题"),
    "description": _str_prop("需求描述"),
    "acceptance_criteria": _str_prop("验收标准"),
    "status": _enum_prop(
        StoryStatus,
        "需求状态：draft=草稿，active=进行中，in_review=评审中，"
        "accepted=已验收，closed=已关闭",
    ),
    "priority": _enum_prop(
        StoryPriority, "优先级：low=低，medium=中，high=高，urgent=紧急"
    ),
    "estimate_points": _int_prop("预估故事点"),
    "project_id": _int_prop("所属项目 ID"),
    "assignee_id": _int_prop("指派人用户 ID（见 list_users），可空"),
}

_TASK_PROPS: dict[str, Any] = {
    "title": _str_prop("任务标题"),
    "description": _str_prop("任务描述"),
    "status": _enum_prop(
        TaskStatus,
        "任务状态：todo=待开始，in_progress=进行中，review=待评审，"
        "done=已完成，cancelled=已取消",
    ),
    "priority": _enum_prop(
        TaskPriority, "优先级：low=低，medium=中，high=高，urgent=紧急"
    ),
    "estimate_hours": _num_prop("预估工时（小时）"),
    "consumed_hours": _num_prop("已消耗工时（小时）"),
    "due_date": _date_prop("截止日期 YYYY-MM-DD"),
    "project_id": _int_prop("所属项目 ID"),
    "story_id": _int_prop("关联需求 ID，可空"),
    "assignee_id": _int_prop("指派人用户 ID（见 list_users），可空"),
}

_BUG_PROPS: dict[str, Any] = {
    "title": _str_prop("缺陷标题"),
    "description": _str_prop("缺陷描述"),
    "steps_to_reproduce": _str_prop("复现步骤"),
    "expected_result": _str_prop("预期结果"),
    "actual_result": _str_prop("实际结果"),
    "status": _enum_prop(
        BugStatus,
        "缺陷状态：open=未解决，in_progress=处理中，resolved=已解决，"
        "closed=已关闭，reopened=重新打开",
    ),
    "severity": _enum_prop(
        BugSeverity,
        "严重程度：trivial=轻微，minor=次要，major=重要，"
        "critical=严重，blocker=阻塞",
    ),
    "priority": _enum_prop(
        BugPriority, "优先级：low=低，medium=中，high=高，urgent=紧急"
    ),
    "environment": _str_prop("环境信息，如浏览器/设备/版本"),
    "project_id": _int_prop("所属项目 ID"),
    "assignee_id": _int_prop("指派人用户 ID（见 list_users），可空"),
}

_MEMO_PROPS: dict[str, Any] = {
    "title": _str_prop("备忘录标题"),
    "content": _str_prop("备忘录内容（Markdown）"),
    "category": _str_prop("分类（自由文本），可空"),
    "pinned": _bool_prop("是否置顶"),
}

TOOLS: list[Tool] = [
    Tool(
        name="get_overview",
        description="获取工作台概览：项目/需求/任务/缺陷计数与状态分布等。",
        input_schema=_schema({}),
        handler=_get_overview,
    ),
    Tool(
        name="list_users",
        description="列出全部用户（只读），用于确定 assignee_id / owner_id。",
        input_schema=_schema({}),
        handler=_list_users,
    ),
    *_crud_tools(
        entity="project",
        list_name="list_projects",
        label="项目",
        list_handler=_list_projects,
        list_props={
            "q": _str_prop("按编号/名称搜索"),
            "status": _enum_prop(ProjectStatus, "按项目状态过滤"),
        },
        get_fn=projects_routes.get_project,
        create_fn=projects_routes.create_project,
        update_fn=projects_routes.update_project,
        delete_fn=projects_routes.delete_project,
        create_schema=ProjectCreate,
        update_schema=ProjectUpdate,
        create_props=_PROJECT_PROPS,
        create_required=["code", "name"],
        update_props=_PROJECT_UPDATE_PROPS,
        delete_note="删除项目会级联删除其下全部需求、任务和缺陷；"
        "仅项目负责人或管理员可删除。",
    ),
    *_crud_tools(
        entity="story",
        list_name="list_stories",
        label="需求",
        list_handler=_list_stories,
        list_props={
            "project_id": _int_prop("按项目 ID 过滤"),
            "status": _enum_prop(StoryStatus, "按需求状态过滤"),
            "assignee_id": _int_prop("按指派人用户 ID 过滤"),
            "q": _str_prop("按标题搜索"),
        },
        get_fn=stories_routes.get_story,
        create_fn=stories_routes.create_story,
        update_fn=stories_routes.update_story,
        delete_fn=stories_routes.delete_story,
        create_schema=StoryCreate,
        update_schema=StoryUpdate,
        create_props=_STORY_PROPS,
        create_required=["title", "project_id"],
        update_props=_STORY_PROPS,
    ),
    *_crud_tools(
        entity="task",
        list_name="list_tasks",
        label="任务",
        list_handler=_list_tasks,
        list_props={
            "project_id": _int_prop("按项目 ID 过滤"),
            "story_id": _int_prop("按需求 ID 过滤"),
            "status": _enum_prop(TaskStatus, "按任务状态过滤"),
            "assignee_id": _int_prop("按指派人用户 ID 过滤"),
            "q": _str_prop("按标题搜索"),
        },
        get_fn=tasks_routes.get_task,
        create_fn=tasks_routes.create_task,
        update_fn=tasks_routes.update_task,
        delete_fn=tasks_routes.delete_task,
        create_schema=TaskCreate,
        update_schema=TaskUpdate,
        create_props=_TASK_PROPS,
        create_required=["title", "project_id"],
        update_props=_TASK_PROPS,
    ),
    *_crud_tools(
        entity="bug",
        list_name="list_bugs",
        label="缺陷",
        list_handler=_list_bugs,
        list_props={
            "project_id": _int_prop("按项目 ID 过滤"),
            "status": _enum_prop(BugStatus, "按缺陷状态过滤"),
            "severity": _enum_prop(BugSeverity, "按严重程度过滤"),
            "assignee_id": _int_prop("按指派人用户 ID 过滤"),
            "q": _str_prop("按标题搜索"),
        },
        get_fn=bugs_routes.get_bug,
        create_fn=bugs_routes.create_bug,
        update_fn=bugs_routes.update_bug,
        delete_fn=bugs_routes.delete_bug,
        create_schema=BugCreate,
        update_schema=BugUpdate,
        create_props=_BUG_PROPS,
        create_required=["title", "project_id"],
        update_props=_BUG_PROPS,
    ),
    *_crud_tools(
        entity="memo",
        list_name="list_memos",
        label="备忘录（仅自己的）",
        list_handler=_list_memos,
        list_props={
            "q": _str_prop("按标题或内容搜索"),
            "category": _str_prop("按分类过滤"),
        },
        get_fn=memos_routes.get_memo,
        create_fn=memos_routes.create_memo,
        update_fn=memos_routes.update_memo,
        delete_fn=memos_routes.delete_memo,
        create_schema=MemoCreate,
        update_schema=MemoUpdate,
        create_props=_MEMO_PROPS,
        create_required=["title"],
        update_props=_MEMO_PROPS,
        with_request=False,
    ),
    Tool(
        name="list_comments",
        description="列出某项目/需求/任务/缺陷下的评论。",
        input_schema=_schema(
            {
                "target_type": _enum_prop(
                    CommentTargetType,
                    "评论对象类型：project=项目，story=需求，task=任务，bug=缺陷",
                ),
                "target_id": _int_prop("评论对象 ID"),
            },
            ["target_type", "target_id"],
        ),
        handler=_list_comments,
    ),
    Tool(
        name="add_comment",
        description="给项目/需求/任务/缺陷添加评论，会通知相关成员。",
        input_schema=_schema(
            {
                "target_type": _enum_prop(
                    CommentTargetType,
                    "评论对象类型：project=项目，story=需求，task=任务，bug=缺陷",
                ),
                "target_id": _int_prop("评论对象 ID"),
                "body": _str_prop("评论内容"),
            },
            ["target_type", "target_id", "body"],
        ),
        handler=_add_comment,
    ),
    Tool(
        name="list_notifications",
        description="列出我的站内通知（最新在前）。",
        input_schema=_schema(
            {
                "limit": _int_prop("返回条数，默认 20，最大 100"),
                "unread_only": _bool_prop("只看未读，默认 false"),
            }
        ),
        handler=_list_notifications,
    ),
    Tool(
        name="list_audit_logs",
        description=(
            "列出审计日志（最新在前）。管理员可见全部，普通用户仅可见自己的操作。"
        ),
        input_schema=_schema(
            {
                "limit": _int_prop("返回条数，默认 20，最大 100"),
                "q": _str_prop("按对象名称或请求路径搜索"),
                "action": _enum_prop(
                    AuditAction,
                    "按动作过滤：create/update/delete/login/login_failed/"
                    "logout/password_change",
                ),
                "target_type": _enum_prop(
                    AuditTargetType, "按对象类型过滤"
                ),
                "actor_id": _int_prop("按操作人用户 ID 过滤（仅管理员有效）"),
            }
        ),
        handler=_list_audit_logs,
    ),
    Tool(
        name="search",
        description=(
            "跨模块按标题搜索项目、需求、任务、缺陷和备忘录，每类最多返回 20 条。"
        ),
        input_schema=_schema(
            {"q": _str_prop("搜索关键词")}, ["q"]
        ),
        handler=_search,
    ),
]

TOOLS_BY_NAME: dict[str, Tool] = {tool.name: tool for tool in TOOLS}


# --------------------------------------------------------------------------
# JSON-RPC 2.0 endpoint (MCP Streamable HTTP, stateless)
# --------------------------------------------------------------------------

def _rpc_result(request_id: Any, result: Any) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "result": result}
    )


def _rpc_error(
    request_id: Any,
    code: int,
    message: str,
    http_status: int = 200,
    headers: Optional[dict[str, str]] = None,
) -> JSONResponse:
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        },
        status_code=http_status,
        headers=headers,
    )


def _tool_result(payload: Any, is_error: bool = False) -> dict[str, Any]:
    structured = (
        payload
        if isinstance(payload, dict)
        else {"items": payload, "count": len(payload)}
        if isinstance(payload, list)
        else {"value": payload}
    )
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False, indent=2),
            }
        ],
        "structuredContent": structured,
        "isError": is_error,
    }


def _tool_error(message: str) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": message}],
        "structuredContent": {"error": message},
        "isError": True,
    }


async def _call_tool(
    ctx: ToolContext, name: Any, arguments: Any
) -> dict[str, Any]:
    if not isinstance(name, str) or name not in TOOLS_BY_NAME:
        return _tool_error(f"未知工具：{name}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _tool_error("arguments 必须是对象")
    if name.startswith("delete_") and arguments.get("confirm") is not True:
        return _tool_error(
            f"{name} 是删除操作，必须传 confirm=true 才会执行；"
            "请先向用户确认后再重试。"
        )
    tool = TOOLS_BY_NAME[name]
    try:
        payload = await tool.handler(ctx, arguments)
    except HTTPException as exc:
        await ctx.db.rollback()
        detail = exc.detail
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        return _tool_error(f"HTTP {exc.status_code}：{detail}")
    except ValidationError as exc:
        await ctx.db.rollback()
        return _tool_error(f"参数校验失败：{exc}")
    except ValueError as exc:
        await ctx.db.rollback()
        return _tool_error(str(exc))
    return _tool_result(_serialize(payload))


async def mcp_endpoint(request: Request) -> Response:
    try:
        body = await request.json()
    except Exception:
        return _rpc_error(None, -32700, "Parse error: body 不是合法 JSON")
    if isinstance(body, list):
        return _rpc_error(None, -32600, "Invalid Request: 不支持 batch 请求")
    if not isinstance(body, dict) or not isinstance(body.get("method"), str):
        return _rpc_error(
            body.get("id") if isinstance(body, dict) else None,
            -32600,
            "Invalid Request: 缺少 method",
        )

    request_id = body.get("id")
    method = body["method"]
    params = body.get("params") or {}
    if not isinstance(params, dict):
        params = {}

    async with AsyncSessionLocal() as db:
        user = await _authenticate(request, db)
        if user is None:
            # RFC 9728 challenge: point OAuth-capable clients at the
            # protected-resource metadata so they can discover the
            # authorization server and start the login flow. Personal
            # tokens keep working for clients that send one directly.
            origin = request_origin(request)
            return _rpc_error(
                request_id,
                -32001,
                "Unauthorized: 需要有效的 MCP Token"
                "（Authorization: Bearer slf_...），"
                "可在 SL Flow 设置页创建，或通过 OAuth 登录授权",
                http_status=401,
                headers={
                    "WWW-Authenticate": (
                        "Bearer resource_metadata="
                        f'"{origin}/.well-known/oauth-protected-resource"'
                    )
                },
            )

        if method.startswith("notifications/"):
            return Response(status_code=202)
        if method == "initialize":
            protocol = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
            return _rpc_result(
                request_id,
                {
                    "protocolVersion": protocol,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                    "instructions": INSTRUCTIONS,
                },
            )
        if method == "ping":
            return _rpc_result(request_id, {})
        if method == "tools/list":
            return _rpc_result(
                request_id,
                {
                    "tools": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "inputSchema": tool.input_schema,
                        }
                        for tool in TOOLS
                    ]
                },
            )
        if method == "tools/call":
            ctx = ToolContext(db=db, user=user, request=request)
            result = await _call_tool(
                ctx, params.get("name"), params.get("arguments")
            )
            return _rpc_result(request_id, result)
        return _rpc_error(request_id, -32601, f"Method not found: {method}")


async def mcp_method_not_allowed(request: Request) -> Response:
    # Some MCP clients probe with GET first; include the same discovery
    # header as the 401 response so they can still find the OAuth metadata.
    return JSONResponse(
        {
            "detail": (
                "SL Flow MCP 使用 Streamable HTTP 无状态模式，"
                "请用 POST 发送 JSON-RPC 请求，不提供 SSE 长连接。"
            )
        },
        status_code=405,
        headers={
            "WWW-Authenticate": (
                "Bearer resource_metadata="
                f'"{request_origin(request)}/.well-known/oauth-protected-resource"'
            )
        },
    )
