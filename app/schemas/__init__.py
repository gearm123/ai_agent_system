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


class ChatResponse(BaseModel):
    conversation_id: str
    run_id: str
    reply: str
    steps: list[StepOut]
    pending_approvals: list[str]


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
    created_at: datetime
    updated_at: datetime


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
    created_at: datetime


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


class RunOut(BaseModel):
    id: str
    agent_name: str
    conversation_id: str
    trigger: str
    status: str
    steps: int
    input_tokens: int | None
    output_tokens: int | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None
    step_log: list[StepOut]
