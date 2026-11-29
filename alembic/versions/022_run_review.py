"""Review logs: every Gemini call, tool call, runner decision, and model price.

Revision ID: 022_run_review
Revises: 021_call_usage
Create Date: 2026-11-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "022_run_review"
down_revision: Union[str, None] = "021_call_usage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch:
        batch.add_column(sa.Column("cost", sa.Float(), nullable=True))
        batch.add_column(sa.Column("model_duration_ms", sa.Integer(), nullable=True))
    with op.batch_alter_table("source_items") as batch:
        batch.add_column(sa.Column("text_chars", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("analysis_status", sa.String(length=20), nullable=True))
        batch.add_column(sa.Column("analysis_reason", sa.Text(), nullable=True))
    op.create_table(
        "model_prices",
        sa.Column("model", sa.String(length=80), primary_key=True),
        sa.Column("input_per_million", sa.Float(), nullable=False),
        sa.Column("cached_per_million", sa.Float(), nullable=False),
        sa.Column("output_per_million", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "prompt_versions",
        sa.Column("content_hash", sa.String(length=64), primary_key=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_prompt_versions_kind_name", "prompt_versions", ["kind", "name"])
    op.create_table(
        "gemini_calls",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("run_id", sa.String(length=36), sa.ForeignKey("agent_runs.id"), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("call_number", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(length=80), nullable=False),
        sa.Column("temperature", sa.Float(), nullable=True),
        sa.Column("thinking_budget", sa.Integer(), nullable=True),
        sa.Column("tool_mode", sa.String(length=80), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("thinking_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
        sa.Column("instructions_chars", sa.Integer(), nullable=False),
        sa.Column("person_chars", sa.Integer(), nullable=False),
        sa.Column("clock_chars", sa.Integer(), nullable=False),
        sa.Column("rules_chars", sa.Integer(), nullable=False),
        sa.Column("data_sources_chars", sa.Integer(), nullable=False),
        sa.Column("notes_chars", sa.Integer(), nullable=False),
        sa.Column("page_context_chars", sa.Integer(), nullable=False),
        sa.Column("history_messages", sa.Integer(), nullable=False),
        sa.Column("history_chars", sa.Integer(), nullable=False),
        sa.Column("compacted_results", sa.Integer(), nullable=False),
        sa.Column("full_results", sa.Integer(), nullable=False),
        sa.Column("tool_names", sa.JSON(), nullable=False),
        sa.Column("rules_hash", sa.String(length=64), nullable=False),
        sa.Column("instructions_hash", sa.String(length=64), nullable=False),
        sa.Column("tool_hashes", sa.JSON(), nullable=False),
        sa.Column("note_ids", sa.JSON(), nullable=False),
        sa.Column("response_kind", sa.String(length=32), nullable=False),
        sa.Column("finish_reason", sa.String(length=80), nullable=False),
        sa.Column("safety", sa.JSON(), nullable=False),
        sa.Column("system_note", sa.Text(), nullable=False),
        sa.Column("trigger", sa.String(length=40), nullable=True),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("request_body", sa.JSON(), nullable=True),
    )
    op.create_index("ix_gemini_calls_run", "gemini_calls", ["run_id", "call_number"])
    op.create_index("ix_gemini_calls_conversation", "gemini_calls", ["conversation_id"])
    op.create_index("ix_gemini_calls_started", "gemini_calls", ["started_at"])
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("run_id", sa.String(length=36), sa.ForeignKey("agent_runs.id"), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("gemini_call_number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("result_chars", sa.Integer(), nullable=False),
        sa.Column("truncated_before_model", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_tool_calls_run", "tool_calls", ["run_id"])
    op.create_index("ix_tool_calls_conversation", "tool_calls", ["conversation_id"])
    op.create_index("ix_tool_calls_started", "tool_calls", ["started_at"])
    op.create_table(
        "run_events",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("run_id", sa.String(length=36), sa.ForeignKey("agent_runs.id"), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_run_events_run", "run_events", ["run_id", "seq"])
    op.create_index("ix_run_events_conversation", "run_events", ["conversation_id"])
    op.create_index("ix_run_events_created", "run_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_run_events_created", table_name="run_events")
    op.drop_index("ix_run_events_conversation", table_name="run_events")
    op.drop_index("ix_run_events_run", table_name="run_events")
    op.drop_table("run_events")
    op.drop_index("ix_tool_calls_started", table_name="tool_calls")
    op.drop_index("ix_tool_calls_conversation", table_name="tool_calls")
    op.drop_index("ix_tool_calls_run", table_name="tool_calls")
    op.drop_table("tool_calls")
    op.drop_index("ix_gemini_calls_started", table_name="gemini_calls")
    op.drop_index("ix_gemini_calls_conversation", table_name="gemini_calls")
    op.drop_index("ix_gemini_calls_run", table_name="gemini_calls")
    op.drop_table("gemini_calls")
    op.drop_index("ix_prompt_versions_kind_name", table_name="prompt_versions")
    op.drop_table("prompt_versions")
    op.drop_table("model_prices")
    with op.batch_alter_table("source_items") as batch:
        batch.drop_column("analysis_reason")
        batch.drop_column("analysis_status")
        batch.drop_column("text_chars")
    with op.batch_alter_table("agent_runs") as batch:
        batch.drop_column("model_duration_ms")
        batch.drop_column("cost")
