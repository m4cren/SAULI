from pydantic import BaseModel, Field


class UserResponse(BaseModel):
    id: str
    email: str | None = None
    name: str | None = None
    avatar_url: str | None = None
    role: str | None = None
    auth_provider: str | None = None
    auth_providers: list[str] = Field(default_factory=list)
