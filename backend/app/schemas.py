from pydantic import BaseModel, Field


class IdentitySearchIn(BaseModel):
    name: str = ""
    linkedin_url: str = ""
    location: str = ""
    organisation: str = ""


class IdentityConfirmIn(BaseModel):
    search_id: str
    candidate_id: str
    display_name: str | None = None
    extra_evidence_candidate_ids: list[str] = Field(default_factory=list)


class ReviewIn(BaseModel):
    action: str  # approve | reject | reset | correct
    note: str = ""
    corrected_excerpt: str | None = None
    corrections: dict | None = None


class ChatIn(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    conversation_id: str | None = None


class VisibilityIn(BaseModel):
    visibility: str
