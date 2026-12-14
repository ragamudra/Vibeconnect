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


class ChatTurn(BaseModel):
    question: str = Field(max_length=1000)
    answer: str = Field(max_length=6000)
    question_type: str | None = Field(default=None, max_length=40)


class ChatIn(BaseModel):
    """One question plus the last few turns of this conversation, kept by the browser. (Each question and
    answer is also logged for the owner: see services/counters.py.)"""
    question: str = Field(min_length=2, max_length=1000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=6)


class VisibilityIn(BaseModel):
    visibility: str


class UploadIn(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=4, max_length=14_000_000)  # ~10 MB file
    title: str = Field(default="", max_length=300)


class AddSourceIn(BaseModel):
    url: str = Field(min_length=8, max_length=1000, pattern=r"^https?://")
    title: str = ""
    text: str = Field(default="", max_length=200_000)  # optional pasted document text
    published_date: str | None = Field(default=None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$")
