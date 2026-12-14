"""Database models — mapped onto the existing Supabase ``public`` schema."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlmodel import JSON, Column, SQLModel
from sqlalchemy import String
from sqlmodel import Field as SQLField

from core.config import now_utc


class Component(SQLModel, table=True):
    __tablename__ = "components"

    id: int | None = SQLField(default=None, primary_key=True)
    slug: str
    name: str
    library_name: str | None = None
    library_ids: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    buy_links: list[dict[str, Any]] = SQLField(default_factory=list, sa_column=Column(JSON))
    datasheet_url: str | None = None
    aliases: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    source_url: str | None = None
    source_name: str | None = None
    image_source_url: str | None = None
    discovery_query: str | None = None
    discovered_at: datetime | None = None
    verified_at: datetime | None = None
    protocols: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    verification_sources: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    description: str | None = None
    is_controller: bool = False
    cpp_class_name: str | None = None
    header_file: str | None = None
    category: str = "Component"
    visual_type: str = "generic"
    thumbnail: str = "generic"
    width: int = 140
    height: int = 100
    created_at: datetime | None = None
    updated_at: datetime | None = None


class PinRow(SQLModel, table=True):
    __tablename__ = "pins"

    id: int | None = SQLField(default=None, primary_key=True)
    component_id: int = SQLField(foreign_key="components.id", index=True, ondelete="CASCADE")
    name: str
    label: str
    side: str = "left"
    x: float = 0
    y: float = 0
    role: str = "gpio"
    voltage: float | None = None
    is_input: bool = False
    is_output: bool = False
    capabilities: str | None = None
    created_at: datetime | None = None


class ProjectRow(SQLModel, table=True):
    __tablename__ = "projects"

    id: int | None = SQLField(default=None, primary_key=True)
    name: str
    description: str = ""
    board_id: str | None = SQLField(default=None, sa_column=Column(String, nullable=True))
    user_id: UUID | None = SQLField(default=None)
    path: str | None = SQLField(default=None)
    viewport: dict[str, Any] = SQLField(
        default_factory=lambda: {"x": 0, "y": 0, "zoom": 1}, sa_column=Column(JSON)
    )
    version_number: str | None = None
    # These columns are NOT NULL in Postgres with a `default now()`, but that
    # default only applies when the column is omitted from the INSERT. SQLModel
    # always emits it, so we supply the value from Python.
    created_at: datetime = SQLField(default_factory=now_utc)
    updated_at: datetime = SQLField(default_factory=now_utc)


class ProjectComponentRow(SQLModel, table=True):
    __tablename__ = "project_components"

    id: int | None = SQLField(default=None, primary_key=True)
    project_id: int = SQLField(foreign_key="projects.id", index=True, ondelete="CASCADE")
    component_id: int = SQLField(foreign_key="components.id")
    instance_name: str
    x: float = 480
    y: float = 280
    rotation: int = 0
    config: dict[str, Any] = SQLField(default_factory=dict, sa_column=Column(JSON))
    created_at: datetime = SQLField(default_factory=now_utc)


class ProjectConnectionRow(SQLModel, table=True):
    __tablename__ = "project_connections"

    id: int | None = SQLField(default=None, primary_key=True)
    project_id: int = SQLField(foreign_key="projects.id", index=True, ondelete="CASCADE")
    from_instance_id: int = SQLField(foreign_key="project_components.id", ondelete="CASCADE")
    from_pin_label: str
    to_instance_id: int = SQLField(foreign_key="project_components.id", ondelete="CASCADE")
    to_pin_label: str
    label: str | None = None
    color: str | None = None
    created_at: datetime = SQLField(default_factory=now_utc)


class CodeFileRow(SQLModel, table=True):
    __tablename__ = "code_files"

    id: int | None = SQLField(default=None, primary_key=True)
    project_id: int = SQLField(foreign_key="projects.id", index=True, ondelete="CASCADE")
    path: str
    language: str = "c"
    content: str = ""
    updated_at: datetime = SQLField(default_factory=now_utc)


class ConversationRow(SQLModel, table=True):
    """The agent chat history for a project, stored as a single JSON blob.

    One row per project (the whole message list is replaced on each save). This
    mirrors how the frontend persists ``aiMessages`` to localStorage, so the two
    can stay in sync without modelling each message as its own table.
    """

    __tablename__ = "conversations"

    id: int | None = SQLField(default=None, primary_key=True)
    project_id: int = SQLField(foreign_key="projects.id", index=True, unique=True, ondelete="CASCADE")
    history: list[Any] = SQLField(default_factory=list, sa_column=Column(JSON))
    updated_at: datetime = SQLField(default_factory=now_utc)


class AIUsageRow(SQLModel, table=True):
    """One completed LLM call, recorded from the shared LLM client."""
    __tablename__ = "ai_usage"
    id: int | None = SQLField(default=None, primary_key=True)
    user_id: UUID = SQLField(index=True)
    project_id: int | None = SQLField(default=None, foreign_key="projects.id", index=True, ondelete="SET NULL")
    provider: str = ""
    model: str = ""
    request_type: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    created_at: datetime = SQLField(default_factory=now_utc)


class UserProfileRow(SQLModel, table=True):
    """Onboarding answers and entitlements for one account (``public.user_profiles``)."""
    __tablename__ = "user_profiles"
    user_id: UUID = SQLField(primary_key=True)
    company_name: str | None = None
    phone_number: str | None = None
    role: str | None = None
    about: str | None = None
    primary_use_case: str | None = None
    company_size: str | None = None
    referral_source: str | None = None
    project_limit_unlocked: bool = False
    premium_unlocked: bool = False
    willing_to_pay: bool | None = None
    project_limit_feedback: str | None = None
    willingness_prompted_at: datetime | None = None
    willingness_answered_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime = SQLField(default_factory=now_utc)


class ProductEventRow(SQLModel, table=True):
    """A product-funnel event (``public.product_events``)."""
    __tablename__ = "product_events"
    id: int | None = SQLField(default=None, primary_key=True)
    user_id: UUID = SQLField(index=True)
    project_id: int | None = SQLField(default=None, foreign_key="projects.id", ondelete="SET NULL")
    event_type: str
    event_metadata: dict[str, Any] = SQLField(default_factory=dict, sa_column=Column("metadata", JSON))
    created_at: datetime = SQLField(default_factory=now_utc)
