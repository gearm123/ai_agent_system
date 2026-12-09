"""Shared types for agents, tools, and a single run."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings


@dataclass
class AgentPermissions:
    drive_folders: list[str] = field(default_factory=list)
    company_api_paths: list[str] = field(default_factory=list)
    delegate_agents: list[str] = field(default_factory=list)
    enforce_customer_scope: bool = False
    record_folders: list[str] | None = None  # set for a visitor: the only synced company records they may see


@dataclass
class AgentConfig:
    name: str
    title: str
    description: str
    model: str | None
    instructions: str
    tools: list[str]
    max_steps: int
    memory_enabled: bool
    temperature: float | None
    permissions: AgentPermissions
    data_sources: list[str] = field(default_factory=list)


@dataclass
class ToolContext:
    agent_name: str
    customer_id: str
    user_id: str | None
    conversation_id: str
    run_id: str
    settings: Settings
    session: AsyncSession
    permissions: AgentPermissions
    context: dict[str, Any]
    delegation_depth: int
    gemini: Any
    registry: Any
    agents: dict[str, AgentConfig]
    data_sources: list[str] = field(default_factory=list)
    parent_conversation_id: str | None = None
    parent_run_id: str | None = None
    caller: str = "automation"  # staff, visitor or automation; see app/core/write_policy.py
    pane: Any = None  # the Office task pane the run came from, for client tools


@dataclass
class NeutralMessage:
    role: str
    type: str
    content: dict[str, Any]


@dataclass
class StepSummary:
    name: str
    args: dict[str, Any]
    result: str


@dataclass
class RunResult:
    conversation_id: str
    run_id: str
    reply: str
    steps: list[StepSummary]
    pending_approvals: list[str]
    status: str
    handled_by: str = "agent"
    error: str | None = None
    delegations: list[dict[str, Any]] = field(default_factory=list)
