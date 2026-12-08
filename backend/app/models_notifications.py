"""Owner-configured notification targets and deduplicated delivery claims."""

from sqlmodel import Field, SQLModel

from app.clock import now_iso


class NotificationTarget(SQLModel, table=True):
    provider: str = Field(primary_key=True)
    encrypted_config: str
    enabled: bool = False
    updated_at: str = Field(default_factory=now_iso)


class NotificationDelivery(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    provider: str
    status: str = "sending"
    created_at: str = Field(default_factory=now_iso)
