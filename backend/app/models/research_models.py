"""Evidence-only researcher decisions. No final-answer action exists."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ResearchDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    action: Literal['search', 'read', 'compare', 'finish']
    query: str | None = Field(default=None, min_length=1, max_length=500)
    passage_ids: list[str] | None = Field(default=None, min_length=1, max_length=2)
    selected_ids: list[str] | None = Field(default=None, min_length=1, max_length=5)

    @model_validator(mode='after')
    def arguments(self):
        if self.selected_ids is not None and (self.action != 'finish' or len(set(self.selected_ids)) != len(self.selected_ids)):
            raise ValueError('Only finish can select distinct evidence IDs.')
        if self.selected_ids and any(not key.strip() or len(key) > 200 for key in self.selected_ids):
            raise ValueError('Invalid selected evidence ID.')
        if (self.action == 'search') != (self.query is not None):
            raise ValueError('Only search requires a query.')
        expected = {'read': 1, 'compare': 2}.get(self.action)
        if expected:
            if not self.passage_ids or len(set(self.passage_ids)) != expected or len(self.passage_ids) != expected:
                raise ValueError('Wrong passage count.')
            if any(not key.strip() or len(key) > 200 for key in self.passage_ids):
                raise ValueError('Invalid passage ID.')
        elif self.passage_ids is not None:
            raise ValueError('Unexpected passage IDs.')
        return self


class SourcePlan(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    objective: str = Field(min_length=1, max_length=600)
    sources: Literal['documents', 'web', 'both']
    document_query: str = Field(default='', max_length=500)
    web_query: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def queries(self):
        if self.sources in {'documents', 'both'} and not self.document_query.strip():
            raise ValueError('Document query required.')
        if self.sources in {'web', 'both'} and not self.web_query.strip():
            raise ValueError('Public query required.')
        return self


class AutonomousDecision(BaseModel):
    """Next step chosen by the autonomous agent. The server still checks that it is allowed."""
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    action: Literal['search_documents', 'search_web', 'read', 'compare', 'ask_user', 'write', 'stop']
    goal: str | None = Field(default=None, max_length=500)
    missing: list[str] | None = Field(default=None, max_length=5)
    query: str | None = Field(default=None, max_length=500)
    passages: list[str] | None = Field(default=None, max_length=5)
    question: str | None = Field(default=None, max_length=300)

    @model_validator(mode='after')
    def arguments(self):
        if self.action.startswith('search') and not self.query:
            raise ValueError('A search requires a query.')
        count = {'read': 1, 'compare': 2}.get(self.action)
        if count and (not self.passages or len(self.passages) != count or len(set(self.passages)) != count):
            raise ValueError('Wrong passage count.')
        if self.action == 'ask_user' and not (self.question or '').endswith('?'):
            raise ValueError('ask_user requires one question ending in ?.')
        return self


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    approved: bool
    feedback: str = Field(min_length=1, max_length=1200)
    next_step: Literal['reject', 'research', 'revise'] = 'reject'

    @model_validator(mode='after')
    def valid_route(self):
        if self.approved and self.next_step != 'reject':
            raise ValueError('An approved answer cannot request correction')
        return self


class ResearchTask(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=400)
    source: Literal['documents', 'web']


class TeamPlan(BaseModel):
    """Sub-questions chosen by the research lead, or one clarification."""
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    goal: str | None = Field(default=None, max_length=500)
    tasks: list[ResearchTask] = Field(default_factory=list, max_length=3)
    ask_user: str | None = Field(default=None, max_length=300)

    @model_validator(mode='after')
    def one_outcome(self):
        if bool(self.tasks) == bool(self.ask_user):
            raise ValueError('Return either tasks or ask_user.')
        if self.ask_user and not self.ask_user.endswith('?'):
            raise ValueError('ask_user must be a question.')
        return self


class TaskVerdict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    task: int
    status: Literal['proven', 'incomplete', 'contradictory']
    feedback: str = Field(default='', max_length=400)


class EvidenceReview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    verdicts: list[TaskVerdict] = Field(max_length=3)


class AnswerReview(BaseModel):
    """Every numbered sentence must appear in exactly one list; the server checks it."""
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    supported: list[int]
    unsupported: list[int]
    no_claim: list[int]
    complete: bool
    feedback: str = Field(default='', max_length=1200)
    research_task: int | None = None
