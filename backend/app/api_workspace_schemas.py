from base64 import b64decode
from binascii import Error as Base64Error
from datetime import datetime
from json import dumps
import re
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, Field, FiniteFloat, JsonValue, StrictBool, StrictInt, StringConstraints, field_validator, model_validator

from .api_targets import HttpMethod, TargetId, canonical_origin, path_segments
from .api_testing import AssertionInput, FIELD_PATTERN, QueryInput, TestRunResult
from .schemas import InputSchema


DEMO_TARGET = "local-demo"
DRAFT_TARGET = "unconfigured"
DEFAULT_HTTP_REQUEST_TIMEOUT_MS = 30_000
MAX_HTTP_REQUEST_TIMEOUT_MS = 120_000
VARIABLE_NAME = r"^[A-Za-z_][A-Za-z0-9_]{0,31}$"
WorkspaceId = Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
WorkspaceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
VariableName = Annotated[str, StringConstraints(pattern=VARIABLE_NAME)]
DatasetReadMode = Literal['sequential', 'stop', 'cycle', 'random']
VariableReference = Annotated[str, StringConstraints(pattern=r'^\{\{[A-Za-z_][A-Za-z0-9_]{0,31}\}\}$')]
SecretOrVariable = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
FieldPath = Annotated[str, StringConstraints(pattern=FIELD_PATTERN, max_length=128)]
HeaderName = Annotated[str, StringConstraints(pattern=r'^[A-Za-z][A-Za-z0-9_.-]{0,63}$')]
JsonScalar = StrictBool | StrictInt | FiniteFloat | Annotated[str, StringConstraints(max_length=1024)] | None
RunStatus = Literal["completed", "passed", "failed", "error"]
VARIABLE = re.compile(r'\{\{([A-Za-z_][A-Za-z0-9_]{0,31})\}\}', re.ASCII)
BLOCKED_HEADERS = {
    'host', 'connection', 'content-length', 'transfer-encoding', 'accept-encoding', 'upgrade', 'te',
    'trailer', 'keep-alive', 'set-cookie', 'forwarded',
}
DEBUG_HEADERS = {'authorization', 'cookie', 'origin', 'referer'}


def allowed_header(name: str) -> bool:
    key = name.lower()
    return key not in BLOCKED_HEADERS and not key.startswith(('proxy-', 'x-forwarded-', 'x-testfusion-'))


def is_secret_key(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return normalized in {"authorization", "auth", "credential", "credentials", "cookie", "setcookie", "session", "sessionid", "sig"} or normalized.endswith(
        ("password", "passwd", "token", "secret", "apikey", "accesskey", "privatekey", "signature", "sessionid")
    )


def contains_secret_key(value: JsonValue) -> bool:
    if isinstance(value, dict):
        return any(is_secret_key(key) or contains_secret_key(item) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_secret_key(item) for item in value)
    return False


def assert_no_literal_secrets(value: JsonValue) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if is_secret_key(key):
                if not isinstance(item, str) or not VARIABLE.fullmatch(item):
                    raise ValueError('secret fields must contain a variable reference')
            else:
                assert_no_literal_secrets(item)
    elif isinstance(value, list):
        for item in value:
            assert_no_literal_secrets(item)


class RequestHeader(InputSchema):
    allow_debug_values: ClassVar[bool] = False
    name: HeaderName
    value: str = Field(min_length=1, max_length=2048, pattern=r'^[!-~](?:[ -~]*[!-~])?$', repr=False)
    enabled: bool = Field(default=True, strict=True)

    @model_validator(mode='after')
    def validate_header(self):
        if not allowed_header(self.name):
            raise ValueError('reserved request header')
        return self


class DebugHeader(RequestHeader):
    allow_debug_values = True


class CookieInput(InputSchema):
    name: HeaderName
    value: SecretOrVariable = Field(repr=False)


class NoAuth(InputSchema):
    kind: Literal['none'] = 'none'


class BearerAuth(InputSchema):
    kind: Literal['bearer']
    token: SecretOrVariable = Field(repr=False)


class BasicAuth(InputSchema):
    kind: Literal['basic']
    username: SecretOrVariable
    password: SecretOrVariable = Field(repr=False)


class ApiKeyAuth(InputSchema):
    kind: Literal['api_key']
    name: HeaderName
    value: SecretOrVariable = Field(repr=False)

    @field_validator('name')
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not allowed_header(value) or value.lower() == 'content-type':
            raise ValueError('reserved API key header')
        return value


class RequestFile(InputSchema):
    name: HeaderName
    filename: Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9_. -]{1,100}$')]
    content_base64: str = Field(max_length=32_768, repr=False)

    @field_validator('content_base64')
    @classmethod
    def validate_content(cls, value: str) -> str:
        try:
            if len(b64decode(value, validate=True)) > 24 * 1024:
                raise ValueError('file part exceeds the upload limit')
        except Base64Error:
            raise ValueError('file part is not valid base64') from None
        return value


class Extraction(InputSchema):
    name: VariableName
    source: Literal['json', 'regex', 'header']
    field: str = Field(min_length=1, max_length=128)
    secret: bool = False
    visible: bool = True
    group: int = Field(default=0, strict=True, ge=0, le=16)

    @model_validator(mode='after')
    def validate_field(self):
        if self.source == 'json':
            self.field = re.sub(r'\[(\d+)\]', r'.\1', self.field.removeprefix('$')).lstrip('.')
            if not re.fullmatch(FIELD_PATTERN, self.field, re.ASCII):
                raise ValueError('invalid JSON field path')
        if self.source == 'header' and not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,63}', self.field):
            raise ValueError('invalid response header name')
        if self.source == 'regex':
            try:
                if self.group > re.compile(self.field).groups:
                    raise ValueError('invalid regular expression group')
            except re.error:
                raise ValueError('invalid regular expression') from None
        return self


class WorkspaceRequest(InputSchema):
    allow_debug_values: ClassVar[bool] = False
    target_id: TargetId
    origin: str | None = Field(default=None, max_length=240)
    method: HttpMethod
    path: str = Field(min_length=1, max_length=512)
    query: list[QueryInput] = Field(default_factory=list, max_length=24)
    headers: list[RequestHeader] = Field(default_factory=list, max_length=24)
    disabled_inherited_headers: list[HeaderName] = Field(default_factory=list, max_length=48)
    cookies: list[CookieInput] = Field(default_factory=list, max_length=6)
    auth: Annotated[NoAuth | BearerAuth | BasicAuth | ApiKeyAuth, Field(discriminator='kind')] = Field(default_factory=NoAuth)
    body_mode: Literal['none', 'json', 'form', 'multipart', 'raw'] = 'json'
    json_body: JsonValue = None
    form_body: list[QueryInput] = Field(default_factory=list, max_length=24)
    files: list[RequestFile] = Field(default_factory=list, max_length=2)
    raw_body: str = Field(default='', max_length=12_000, repr=False)
    raw_content_type: Literal['text/plain', 'application/xml', 'application/octet-stream', 'application/json'] = 'text/plain'
    pre_script: str = Field(default='', max_length=4096, repr=False)
    timeout_ms: int = Field(default=DEFAULT_HTTP_REQUEST_TIMEOUT_MS, strict=True, ge=250, le=MAX_HTTP_REQUEST_TIMEOUT_MS)
    assertions: list[AssertionInput] = Field(default_factory=list, max_length=16)
    extract: list[Extraction] = Field(default_factory=list, max_length=12)

    @field_validator('origin')
    @classmethod
    def validate_origin(cls, origin: str | None) -> str | None:
        return canonical_origin(origin) if origin is not None else None

    @field_validator("path")
    @classmethod
    def require_relative_path(cls, path: str) -> str:
        path_segments(VARIABLE.sub('variable', path))
        return path

    @field_validator('disabled_inherited_headers')
    @classmethod
    def deduplicate_disabled_headers(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in value:
            lower = item.lower()
            if lower not in seen:
                seen.add(lower)
                cleaned.append(item)
        return cleaned

    @model_validator(mode="after")
    def check_saved_request(self):
        active_headers = [item.name.lower() for item in self.headers if item.enabled]
        if len(set(active_headers)) != len(active_headers):
            raise ValueError('duplicate headers are not allowed')
        for rows in (self.cookies, self.extract):
            if len({item.name for item in rows}) != len(rows):
                raise ValueError('duplicate names are not allowed')
        bodies = {'json': self.json_body is not None, 'form': bool(self.form_body), 'raw': bool(self.raw_body)}
        allowed_body_fields = {'form'} if self.body_mode == 'multipart' else {self.body_mode}
        if any(in_use and key not in allowed_body_fields for key, in_use in bodies.items()) or (self.files and self.body_mode != 'multipart'):
            raise ValueError('request body fields do not match the body mode')
        if self.method in {'GET', 'HEAD', 'OPTIONS'} and (any(bodies.values()) or self.files):
            raise ValueError('this HTTP method does not accept a request body')
        if self.json_body is not None:
            if len(dumps(self.json_body, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 24 * 1024:
                raise ValueError('request body exceeds the size limit')
        if len(self.raw_body.encode('utf-8')) > 24 * 1024:
            raise ValueError('request body exceeds the size limit')
        return self


class DebugRequest(WorkspaceRequest):
    allow_debug_values = True
    headers: list[DebugHeader] = Field(default_factory=list, max_length=24, repr=False)
    query: list[QueryInput] = Field(default_factory=list, max_length=24, repr=False)
    json_body: JsonValue = Field(default=None, repr=False)
    form_body: list[QueryInput] = Field(default_factory=list, max_length=24, repr=False)


class FieldDescription(InputSchema):
    name: str = Field(min_length=1, max_length=64)
    location: Literal['path', 'query', 'header', 'body', 'form']
    required: bool | None = None
    kind: Literal['string', 'integer', 'number', 'boolean', 'array', 'object', 'unknown'] = 'unknown'
    minimum: float | None = Field(default=None, ge=-1e12, le=1e12)
    maximum: float | None = Field(default=None, ge=-1e12, le=1e12)
    min_length: float | None = Field(default=None, ge=0, le=1e12)
    max_length: float | None = Field(default=None, ge=0, le=1e12)
    enum_count: int | None = Field(default=None, ge=0, le=100)


class InterfaceEvidence(InputSchema):
    source: Literal['openapi', 'observed'] = 'observed'
    status_codes: list[Annotated[int, Field(strict=True, ge=100, le=599)]] = Field(default_factory=list, max_length=24)
    fields: list[FieldDescription] = Field(default_factory=list, max_length=48)
    auth_declared: bool = False


class CaseInput(InputSchema):
    name: WorkspaceName
    request: WorkspaceRequest
    collection_id: WorkspaceId | None = None
    folder_id: WorkspaceId | None = None
    flow_id: WorkspaceId | None = None
    analysis: InterfaceEvidence | None = None


class CaseRecord(CaseInput):
    id: int
    sort_order: int = 0
    last_status: RunStatus | None = None
    last_run_at: datetime | None = None


class ScenarioStep(InputSchema):
    case_id: WorkspaceId
    enabled: bool = Field(default=True, strict=True)
    wait_ms: int = Field(default=0, strict=True, ge=0, le=10_000)
    extract: dict[VariableName, FieldPath] = Field(default_factory=dict, max_length=8)
    extract_headers: dict[VariableName, HeaderName] = Field(default_factory=dict, max_length=8)
    extraction_rules: list[Extraction] = Field(default_factory=list, max_length=16)

    @field_validator('extraction_rules')
    @classmethod
    def distinct_extractions(cls, rules: list[Extraction]) -> list[Extraction]:
        if len({rule.name for rule in rules}) != len(rules):
            raise ValueError('duplicate extraction variables')
        return rules


class ScenarioInput(InputSchema):
    name: WorkspaceName
    steps: list[ScenarioStep] = Field(default_factory=list, max_length=30)
    failure_policy: Literal['stop', 'continue'] = 'stop'
    collection_id: WorkspaceId | None = None
    folder_id: WorkspaceId | None = None
    dataset_id: WorkspaceId | None = None
    repeat: int = Field(default=1, strict=True, ge=1, le=100)
    read_mode: DatasetReadMode | None = None


class ScenarioRecord(ScenarioInput):
    id: int
    sort_order: int = 0


class LiveExtraction(BaseModel):
    name: str
    value: JsonScalar
    case_id: int | None
    scenario_id: int | None
    collection_id: int | None
    folder_id: int | None
    origin: str | None
    target_id: str | None = None
    step: int
    field: str
    source: str
    secret: bool


class RunStep(BaseModel):
    case_id: int | None
    name: str
    result: TestRunResult
    step_number: int | None = None
    wait_ms: int = 0
    skipped: bool = False


class RunRecord(BaseModel):
    id: int
    case_id: int | None
    scenario_id: int | None
    name: str
    created_at: datetime
    status: RunStatus
    steps: list[RunStep]
    environment_name: str | None = None
    live_extractions: list[LiveExtraction] = Field(default_factory=list)


class Workspace(BaseModel):
    cases: list[CaseRecord]
    scenarios: list[ScenarioRecord]
    runs: list[RunRecord]


class ImportInput(InputSchema):
    format: Literal['openapi', 'curl', 'browser', 'postman', 'headers', 'body']
    text: str = Field(min_length=1, max_length=256 * 1024, repr=False)

    @field_validator("text")
    @classmethod
    def bound_bytes(cls, text: str) -> str:
        if not text.strip() or len(text.encode("utf-8")) > 256 * 1024:
            raise ValueError("unsupported import size")
        return text


class ImportDraft(CaseInput):
    warnings: list[str]


class ImportResult(BaseModel):
    drafts: list[ImportDraft]


class ClipboardDraft(ImportDraft):
    request: DebugRequest


class ClipboardResult(BaseModel):
    drafts: list[ClipboardDraft]
