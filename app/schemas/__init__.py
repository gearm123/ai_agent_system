"""Request and response models."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class InputDocument(BaseModel):
    name: str = Field(min_length=1)
    mime_type: str = "text/plain"
    text: str | None = None
    data_base64: str | None = None


class ChatRequest(BaseModel):
    customer_id: str = Field(min_length=1)
    conversation_id: str | None = None
    user_id: str = Field(min_length=1)
    message: str = Field(min_length=1)
    documents: list[InputDocument] = Field(default_factory=list)
    context: dict[str, Any] | None = None


class TaskRequest(BaseModel):
    customer_id: str = Field(min_length=1)
    task: str = Field(min_length=1)
    user_id: str | None = None
    context: dict[str, Any] | None = None


class StepOut(BaseModel):
    name: str
    args: dict[str, Any]
    result: str


class DelegationOut(BaseModel):
    agent: str
    status: str
    run_id: str | None = None
    approval_ids: list[str] = Field(default_factory=list)


class ChatResponse(BaseModel):
    conversation_id: str
    run_id: str
    reply: str
    steps: list[StepOut]
    pending_approvals: list[str]
    status: str = "completed"
    handled_by: str = "agent"
    delegations: list[DelegationOut] = Field(default_factory=list)


class AgentOut(BaseModel):
    name: str
    title: str
    description: str
    tools: list[str]
    data_sources: list[str] = Field(default_factory=list)


class AgentDetail(AgentOut):
    model: str | None = None
    max_steps: int
    memory_enabled: bool


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    customer_id: str
    agent_name: str
    user_id: str | None
    title: str | None
    trigger: str
    status: str
    channel: str = "web"
    handled_by: str = "agent"
    assigned_to: str | None = None
    escalation_reason: str | None = None
    escalation_summary: str | None = None
    escalation_contact: dict | None = None
    escalated_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class InboxItem(BaseModel):
    id: str
    agent_name: str
    user_id: str | None
    title: str | None
    escalation_reason: str | None
    escalation_summary: str | None
    escalation_contact: dict | None = None
    escalated_at: datetime | None
    waiting_seconds: int
    assigned_to: str | None
    handled_by: str


class StaffReply(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class ConversationPatch(BaseModel):
    title: str | None = None
    status: str | None = None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    seq: int
    role: str
    type: str
    content: dict[str, Any]
    author_id: str | None = None
    created_at: datetime


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class NoteIn(BaseModel):
    customer_id: str = Field(min_length=1)
    content: str = Field(min_length=1)
    user_id: str | None = None
    created_by: str | None = None


class NoteUpdate(BaseModel):
    customer_id: str = Field(min_length=1)
    content: str = Field(min_length=1)


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    customer_id: str
    agent_name: str
    user_id: str | None
    content: str
    source: str
    created_by: str | None
    created_at: datetime
    active: bool


class ApprovalOut(BaseModel):
    id: str
    agent_name: str
    conversation_id: str
    run_id: str | None
    action: str
    payload: dict[str, Any]
    summary: str
    status: str
    result: dict[str, Any] | None
    decided_by: str | None
    created_at: datetime
    decided_at: datetime | None


class DecisionIn(BaseModel):
    customer_id: str = Field(min_length=1)
    decided_by: str | None = None
    reason: str | None = None


class CustomerIn(BaseModel):
    name: str = Field(min_length=1)
    agents: list[str]
    sources: list[str] | None = None


class CustomerOut(BaseModel):
    id: str
    name: str
    agents: list[str]
    sources: list[str]


class ChildRunOut(BaseModel):
    id: str
    agent_name: str
    status: str
    steps: int
    input_tokens: int | None
    output_tokens: int | None
    error: str | None


class RunOut(BaseModel):
    id: str
    agent_name: str
    conversation_id: str
    parent_run_id: str | None = None
    trigger: str
    status: str
    steps: int
    input_tokens: int | None
    output_tokens: int | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None
    step_log: list[StepOut]
    children: list[ChildRunOut] = Field(default_factory=list)
