"""Owner-configured notification targets and deduplicated delivery claims."""

from sqlmodel import Field, SQLModel

from app.clock import now_iso


class NotificationTarget(SQLModel, table=True):
    provider: str = Field(primary_key=True)
    encrypted_config: str
    enabled: bool = False
    updated_at: str = Field(default_factory=now_iso)


class NotificationDelivery(SQLModel, table=True):
    """One claim per (case, provider, dedupe key).

    ``id`` is a digest of those three, so a second dispatch for the same event
    collides on the primary key and is skipped. A failed row can be retried
    explicitly, which is why the attempt counters and the last error live here.
    """

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    provider: str
    status: str = "sending"
    attempts: int = 0
    last_error: str | None = None
    deadline: bool = False
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
