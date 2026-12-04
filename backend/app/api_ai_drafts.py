import asyncio
from base64 import b64decode
from binascii import Error as Base64Error
from copy import deepcopy
from io import BytesIO
from json import dumps, loads
import logging
import re
from threading import BoundedSemaphore
from typing import Any, Literal
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError

import httpx
from fastapi import APIRouter, Request
from pydantic import Field, ValidationError, model_validator
from sqlalchemy import select

from .ai_config import ModelCredential, get_model_credential
from .api import ApiError, Db, SAME_ORIGIN
from .api_execution import SECRET_HEADER_LINE, SECRET_TEXT
from .api_headers import ApiPoolHeader
from .api_sandbox import SandboxError, sandbox_call
from .api_scope import PoolDefinitionInput, random_value
from .api_targets import canonical_origin
from .api_testing import DemoRunRoute, FIELD_PATTERN, reject_nonfinite
from .api_workspace import WorkspaceChange
from .api_workspace_schemas import (
    DRAFT_TARGET, FieldDescription, ImportDraft, InterfaceEvidence, JsonScalar, VARIABLE_NAME,
    WorkspaceId, WorkspaceRequest, allowed_header, is_secret_key,
)
from .models import AuditLog
from .schemas import InputSchema
from .security import API_PREFIX


class DocAnalyzeRoute(DemoRunRoute):
    max_request_bytes = 2 * 1024 * 1024


router = APIRouter(prefix=f'{API_PREFIX}/api-tests', tags=['api-tests'], route_class=DocAnalyzeRoute)
logger = logging.getLogger(__name__)
CHAT_URLS = {
    'openai': 'https://api.openai.com/v1/chat/completions',
    'deepseek': 'https://api.deepseek.com/chat/completions',
}
CAPACITY = BoundedSemaphore(2)
MODEL_TIMEOUT = 240
DOC_MODEL_TIMEOUT = 300
MAX_PROVIDER_BYTES = 1024 * 1024
MAX_DOC_CHARS = 24_000
MAX_DOC_DRAFTS = 24
METHODS = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}
JSON_FENCE = re.compile(r'```(?:json)?\s*(.*?)\s*```', re.DOTALL | re.IGNORECASE)
HEADER_NAME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,63}$', re.ASCII)
QUERY_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_.-]{0,63}$', re.ASCII)
PATH_PARAM_RE = re.compile(r'(?<!\{)\{([A-Za-z_][A-Za-z0-9_]{0,31})\}(?!\})')
ChangeValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]
CaseCategory = Literal['normal', 'required', 'type', 'boundary', 'malformed', 'auth', 'duplicate', 'business']


class ObservedResponse(InputSchema):
    status_code: int | None = Field(default=None, ge=100, le=599)
    body: str = Field(default='', max_length=4000)


class AnalyzeInput(InputSchema):
    model_config_id: WorkspaceId
    request: WorkspaceRequest
    evidence: InterfaceEvidence = Field(default_factory=InterfaceEvidence)
    observed_response: ObservedResponse | None = None
    objective: str = Field(default='', max_length=200)
    share_metadata: Literal[True] = True
    include_examples: bool = False


class DocAnalyzeInput(InputSchema):
    model_config_id: WorkspaceId
    text: str = Field(default='', max_length=256 * 1024, repr=False)
    docx_base64: str | None = Field(default=None, max_length=2 * 1024 * 1024, repr=False)
    filename: str = Field(default='', max_length=120)
    base_url: str = Field(default='', max_length=240)
    mode: Literal['cases', 'endpoints'] = 'cases'
    objective: str = Field(default='', max_length=200)
    share_metadata: Literal[True] = True


class ProposedChange(InputSchema):
    location: Literal['query', 'body', 'form']
    field: str = Field(min_length=1, max_length=128)
    action: Literal['omit', 'set']
    value: ChangeValue = None


class ProposedAssertion(InputSchema):
    kind: Literal['status', 'json_field', 'text', 'duration']
    field: str = Field(default='', max_length=128)
    operator: Literal['eq', 'ne', 'lte', 'contains'] = 'eq'
    expected: JsonScalar = None


class ProposedExtraction(InputSchema):
    name: str = Field(min_length=1, max_length=32)
    source: Literal['json', 'header'] = 'json'
    field: str = Field(min_length=1, max_length=128)
    secret: bool = False


class ProposedCase(InputSchema):
    name: str = Field(min_length=1, max_length=70)
    purpose: str = Field(min_length=1, max_length=220)
    category: CaseCategory
    changes: list[ProposedChange] = Field(default_factory=list, max_length=8)
    raw_body: str | None = Field(default=None, max_length=4000)
    expected_status: int | None = Field(default=None, ge=100, le=599)
    assertions: list[ProposedAssertion] = Field(default_factory=list, max_length=6)
    extract: list[ProposedExtraction] = Field(default_factory=list, max_length=4)
    omit_auth: bool = False


class ModelAnalysis(InputSchema):
    summary: str = Field(min_length=1, max_length=500)
    notes: list[str] = Field(default_factory=list, max_length=8)
    cases: list[ProposedCase] = Field(min_length=1, max_length=12)


class AiDraft(ImportDraft):
    purpose: str
    category: str
    changes: list[ProposedChange]
    omit_auth: bool


class AnalysisResult(InputSchema):
    summary: str
    notes: list[str]
    drafts: list[AiDraft]


def pool_secret_headers(db: Db, owner_id: int) -> list[str]:
    names = db.scalars(select(ApiPoolHeader.name).where(
        ApiPoolHeader.owner_id == owner_id,
        ApiPoolHeader.enabled.is_(True),
    ))
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        lower = name.lower()
        if is_secret_key(name) and lower not in seen:
            seen.add(lower)
            result.append(name)
    return result


def append_disabled_auth_headers(
    existing: list[str], inherited_auth_headers: list[str] | tuple[str, ...],
) -> list[str]:
    disabled = list(existing)
    seen = {item.lower() for item in disabled}
    for name in (*inherited_auth_headers, 'Authorization', 'Cookie'):
        lower = name.lower()
        if lower not in seen and len(disabled) < 48:
            seen.add(lower)
            disabled.append(name)
    return disabled


def kind_of(value):
    return {str: 'string', bool: 'boolean', int: 'integer', float: 'number',
            dict: 'object', list: 'array'}.get(type(value), 'unknown')


def valid_field_name(label: str) -> bool:
    return bool(label) and len(label) <= 64 and all(char.isalnum() or char in '_.-' for char in label)


def normalize_field_path(raw: str) -> str | None:
    path = raw.strip()
    if path.startswith('$'):
        path = path[1:]
    path = re.sub(r'\[(\d+)\]', r'.\1', path).lstrip('.')
    return path if re.fullmatch(FIELD_PATTERN, path, re.ASCII) else None


def safe_sample(name: str, value):
    if is_secret_key(name):
        return '<敏感示例值>'
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if isinstance(value, str):
        return value[:80]
    if isinstance(value, dict):
        return {str(k): safe_sample(str(k), v) for k, v in list(value.items())[:15] if valid_field_name(str(k))}
    if isinstance(value, list):
        return [safe_sample(name, item) for item in value[:3]]
    return None


def redact_response_body(body: str) -> str:
    text = body.strip()
    if not text:
        return ''
    try:
        parsed = loads(text, parse_constant=reject_nonfinite)
    except (ValueError, RecursionError):
        return scrub_text(text)[:800]

    def mask(data, depth=0):
        if depth > 6:
            return '...'
        if isinstance(data, dict):
            return {
                str(key): ('<已脱敏示例>' if is_secret_key(str(key)) else mask(val, depth + 1))
                for key, val in list(data.items())[:30]
            }
        if isinstance(data, list):
            return [mask(item, depth + 1) for item in data[:5]]
        if isinstance(data, str):
            return data[:120]
        return data

    return dumps(mask(parsed), ensure_ascii=False, allow_nan=False)[:1800]


def scrub_text(text: str) -> str:
    return SECRET_TEXT.sub(lambda match: match[1] + '<已脱敏>', SECRET_HEADER_LINE.sub(
        lambda match: match[1] + '<已脱敏>', text,
    ))


def json_from_raw(text: str):
    try:
        return loads(text, parse_constant=reject_nonfinite)
    except (ValueError, RecursionError):
        return None


def describe_interface(details: AnalyzeInput, *, inherited_auth_headers: list[str] | tuple[str, ...] = ()):
    request = details.request
    fields = {(field.location, field.name): field for field in details.evidence.fields if valid_field_name(field.name)}
    samples: dict[str, dict] = {'query': {}, 'form': {}, 'body': {}}
    for row in request.query:
        if valid_field_name(row.name):
            fields.setdefault(('query', row.name), FieldDescription(location='query', name=row.name, kind='string'))
            samples['query'][row.name] = '<敏感示例值>' if is_secret_key(row.name) else row.value[:80]
    for row in request.form_body:
        if valid_field_name(row.name):
            fields.setdefault(('form', row.name), FieldDescription(location='form', name=row.name, kind='string'))
            samples['form'][row.name] = '<敏感示例值>' if is_secret_key(row.name) else row.value[:80]
    for row in request.headers:
        if valid_field_name(row.name) and not is_secret_key(row.name):
            fields.setdefault(('header', row.name), FieldDescription(location='header', name=row.name, kind='string'))
    body = json_from_raw(request.raw_body) if request.body_mode == 'raw' else request.json_body
    if isinstance(body, dict):
        for name, value in body.items():
            if valid_field_name(name):
                fields.setdefault(('body', name), FieldDescription(location='body', name=name, kind=kind_of(value)))
                sample = safe_sample(name, value)
                if sample is not None or value is None:
                    samples['body'][name] = sample

    context: dict = {
        'method': request.method, 'path': request.path, 'body_type': request.body_mode, 'source': details.evidence.source,
        'status_codes': sorted({code for code in details.evidence.status_codes if 100 <= code <= 599}),
        'auth_configured': (
            request.auth.kind != 'none' or bool(request.cookies) or details.evidence.auth_declared
            or bool(inherited_auth_headers)
        ),
        'field_descriptions': [field.model_dump(exclude_none=True) for field in list(fields.values())[:48]],
        'sample_params': {key: val for key, val in samples.items() if val} if details.include_examples else {},
        'goal': scrub_text(details.objective.strip()),
    }
    if details.observed_response is not None and (
        details.observed_response.status_code is not None or details.observed_response.body.strip()
    ):
        context['observed_response'] = {
            'status_code': details.observed_response.status_code,
            'body_sample': redact_response_body(details.observed_response.body),
        }
    return fields, context


SYSTEM_PROMPT = """
你是资深接口自动化测试设计工程师。根据输入的接口方法、路径、实际参数结构、示例值、鉴权状态与真实响应样本（如有），设计可直接运行的测试用例草稿，全部使用中文并严格只输出一个 JSON 对象。

核心规则（必须严格遵守）：
1. 用例名称、测试目的必须与实际发出的请求数据完全一致。
2. 除了 category="normal" 的正向用例可以保留原始请求外，所有其他类别（required、type、boundary、auth、duplicate、business）都必须通过 changes、raw_body 或 omit_auth 对请求做出真实修改；严禁生成“标题写着异常测试但请求参数与原始请求完全相同”的无效用例。
3. 严格贴合 sample_params 里的真实业务字段和业务含义设计数据（例如手机号、验证码、设备信息、状态枚举），不要凭空编造接口里不存在的字段。

设计维度（挑选 5–8 条高价值用例，避免重复凑数）：
1. normal：正常正向请求（保留原始合法参数，验证响应状态码、关键业务字段和耗时）；
2. required：逐一删除关键必填字段（action="omit"）或置空字符串（action="set", value=""）；
3. type：传入错误数据类型或非法格式（例如字符串传数字、手机号格式非法、错误验证码）；
4. boundary：边界值与畸形报文测试：
   - 修改字段边界值（如超长字符串、负数、null、空数组 []）；
   - 如需测试「非法 JSON 格式」或「空请求体」，必须设置 "raw_body": "{\\"broken\\": "（语法残缺的 JSON 字符串）或 "raw_body": ""，此时 changes 设为空数组 []；
5. auth：仅当 auth_configured=true 时，增加一条 omit_auth=true 验证未授权拒绝；
6. business：针对枚举值或业务状态字段（如 loginType、businessType）传入未定义值进行业务校验。

输出字段规范：
- changes 支持操作 query、body、form 三类位置：
  - action 为 "omit"（删除字段）或 "set"（修改字段值）；
  - 修改嵌套 JSON 字段时，field 支持点号路径，例如 "deviceInfo.deviceId"；
  - value 支持字符串、数字、布尔、null、简单数组或简单对象。
- raw_body（可选字符串）：仅当需要发送非法 JSON 语法或纯文本原始报文时填写，填写后系统会自动将请求切换为 raw 模式发送该文本；普通字段修改请使用 changes，不要填 raw_body。
- assertions 数组支持四类断言：
  1) {"kind":"status","operator":"eq","expected":200}（支持 eq/ne）；
  2) {"kind":"json_field","field":"code","operator":"eq","expected":200}（支持 eq/ne/lte/contains，field 用点号路径）；
  3) {"kind":"text","expected":"关键字"}（检查响应体包含该文本）；
  4) {"kind":"duration","expected":3000}（耗时上限毫秒）。
  若输入包含 observed_response，请结合真实响应里的状态码和字段结构编写准确断言。
- extract 数组（可选，仅正向用例在响应包含 token/id 等可复用字段时填写）：
  [{"name":"access_token","source":"json","field":"data.token","secret":false}]。

严格返回如下 JSON 结构（不要输出任何额外解释文字）：
{"summary":"接口职责与测试覆盖策略摘要","notes":["需人工核对的业务规则"],"cases":[{"name":"正常请求验证","purpose":"校验合法参数返回成功与核心字段","category":"normal","changes":[],"raw_body":null,"expected_status":200,"assertions":[{"kind":"status","operator":"eq","expected":200},{"kind":"duration","expected":3000}],"extract":[],"omit_auth":false}]}
""".strip()


DOC_SYSTEM_PROMPT = """
你是企业级接口自动化测试分析工程师。用户会提供任意格式的接口文档（可能是 Markdown、纯文本、表格复制、YAML、OpenAPI/Swagger 片段、Word 提取文本、需求说明等）。
请仔细阅读文档内容，识别出其中所有接口，并按指定模式生成可直接运行的接口自动化测试用例草稿，全部使用中文并严格只输出一个 JSON 对象。

工作模式说明：
- mode = "cases"：为文档中的接口设计完整自动化测试用例（正常正向、缺少必填参数、字段类型/格式错误、边界值、鉴权缺失、典型业务异常等），总计返回不超过 18 条最有价值的用例。若文档包含多个接口，请均匀覆盖每个核心接口。
- mode = "endpoints"：仅提取文档中的每个接口，每个接口生成 1 条标准正向用例，最多 20 条。

每条用例的 JSON 字段格式如下：
{
  "name": "简短清晰的用例名称（不超过40字）",
  "purpose": "说明该用例验证什么业务或参数条件",
  "category": "normal | required | type | boundary | auth | duplicate | business",
  "method": "GET | POST | PUT | PATCH | DELETE",
  "url": "文档中的完整 URL（如 http://host:port/api/xxx）或相对路径（如 /api/v1/orders/{{order_id}}）；路径参数请写成 {{变量名}} 或具体示例值",
  "query": [{"name": "page", "value": "1"}],
  "headers": [{"name": "Content-Type", "value": "application/json"}],
  "auth": {"kind": "none | bearer | basic | api_key", "token": "{{auth_token}}", "name": "X-API-Key", "value": "{{api_key}}"},
  "body_mode": "none | json | form",
  "json_body": {"field": "value"},
  "form_body": [{"name": "field", "value": "value"}],
  "expected_status": 200,
  "assertions": [
    {"kind": "status", "operator": "eq", "expected": 200},
    {"kind": "json_field", "field": "code", "operator": "eq", "expected": 0}
  ],
  "extract": [
    {"name": "auth_token", "source": "json", "field": "data.token", "secret": false}
  ],
  "fields": [
    {"name": "sku_id", "location": "body", "kind": "string", "required": true}
  ]
}

约束：
1. GET/HEAD/OPTIONS 请求的 body_mode 必须为 "none" 且 json_body 为 null。
2. 若文档说明了鉴权方式（如 Bearer Token），正向用例在 auth 中配置 bearer（token 用 "{{auth_token}}"），异常鉴权用例将 auth 设为 {"kind":"none"} 且期望 401/403。
3. 若文档里给出了响应字段结构（如 code、token、order_id），请为正向用例补充 json_field 断言和 extract 提取规则。
4. 不要输出解释文字或代码块之外的内容，严格返回如下顶层 JSON：
{"summary":"识别出的接口数量与整体测试设计说明","notes":["文档中缺失或待确认的事项（如域名、鉴权方式、错误码）"],"cases":[...]}
""".strip()


def extract_json_object(text: str) -> dict[str, Any]:
    candidates: list[str] = []
    stripped = text.strip()
    if stripped:
        candidates.append(stripped)
    for match in JSON_FENCE.finditer(text):
        inner = match.group(1).strip()
        if inner:
            candidates.append(inner)
    start, end = text.find('{'), text.rfind('}')
    if start != -1 and end > start:
        candidates.append(text[start:end + 1].strip())

    last_error: Exception | None = None
    for candidate in candidates:
        try:
            parsed = loads(candidate, parse_constant=reject_nonfinite)
            if isinstance(parsed, dict):
                return parsed
        except ValueError as exc:
            last_error = exc
    raise ValueError(f'无法解析 JSON 正文: {last_error or "返回内容为空"}')


async def chat_json(
    credential: ModelCredential,
    system_prompt: str,
    user_payload: dict,
    *,
    timeout: float = MODEL_TIMEOUT,
    max_tokens: int = 8192,
) -> dict[str, Any]:
    is_deepseek_thinking = credential.provider == 'deepseek' and any(
        tag in credential.model_id.lower() for tag in ('v4', 'flash', 'reasoner')
    )
    payload: dict[str, Any] = {
        'model': credential.model_id,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': dumps(user_payload, ensure_ascii=False, allow_nan=False)},
        ],
    }
    if not is_deepseek_thinking:
        payload['response_format'] = {'type': 'json_object'}
        token_limit = 'max_completion_tokens' if credential.provider == 'openai' else 'max_tokens'
        payload[token_limit] = max_tokens

    headers = {'Authorization': f'Bearer {credential.api_key}', 'Accept': 'application/json'}
    async with httpx.AsyncClient(trust_env=True, follow_redirects=False, timeout=timeout) as client:
        async with client.stream('POST', CHAT_URLS[credential.provider], headers=headers, json=payload) as response:
            if response.status_code in {401, 403}:
                raise ApiError(502, 'API_AI_CREDENTIAL_REJECTED', '模型提供商拒绝了当前凭证或模型权限。')
            if response.status_code == 429:
                raise ApiError(429, 'API_AI_PROVIDER_RATE_LIMIT', '模型提供商限制了当前请求，请稍后再试。')
            if response.status_code != 200:
                raise ApiError(502, 'API_AI_PROVIDER_ERROR', f'模型服务返回 HTTP {response.status_code}，请核对模型名称与接口权限。')
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > MAX_PROVIDER_BYTES:
                    raise ValueError('model response over size limit')
                data.extend(chunk)

    document = loads(data, parse_constant=reject_nonfinite)
    choice = document['choices'][0]
    finish_reason = choice.get('finish_reason')
    if finish_reason not in {'stop', None}:
        raise ValueError(f'模型输出未完成 (finish_reason={finish_reason})')

    message = choice.get('message') or {}
    content = str(message.get('content') or '').strip()
    if not content:
        raise ValueError('模型返回正文为空')
    return extract_json_object(content)


async def bounded_chat_json(
    credential: ModelCredential,
    system_prompt: str,
    user_payload: dict,
    *,
    timeout: float = MODEL_TIMEOUT,
    max_tokens: int = 8192,
) -> dict[str, Any]:
    return await asyncio.wait_for(
        chat_json(credential, system_prompt, user_payload, timeout=timeout, max_tokens=max_tokens),
        timeout=timeout,
    )


def sanitize_scalar(value: Any) -> JsonScalar:
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if isinstance(value, str):
        cleaned = ''.join(ch for ch in value if ord(ch) >= 32 and ord(ch) != 127)
        return cleaned[:200]
    return None


def sanitize_change_value(value: Any) -> ChangeValue:
    if isinstance(value, list):
        return [sanitize_scalar(item) for item in value[:10]]
    if isinstance(value, dict):
        return {
            str(k)[:64]: sanitize_scalar(v)
            for k, v in list(value.items())[:10]
            if valid_field_name(str(k)[:64])
        }
    return sanitize_scalar(value)


def normal_scalar(value: JsonScalar) -> bool:
    if not isinstance(value, str):
        return True
    return len(value) <= 200 and not any(ord(char) < 32 or ord(char) == 127 for char in value)


def safe_note(value: str, secret: str) -> str:
    return (value.replace(secret, '••••') if secret else value).strip()


def coerce_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def build_assertions_from_raw(raw_list: Any, fallback_status: Any = None) -> list[dict]:
    built: list[dict] = []
    has_status = False
    kind_alias = {
        'status_code': 'status', 'http_status': 'status',
        'json': 'json_field', 'jsonpath': 'json_field', 'json_path': 'json_field',
        'response_time': 'duration', 'elapsed_ms': 'duration',
        'contains': 'text', 'body': 'text',
    }
    op_alias = {'==': 'eq', '=': 'eq', '!=': 'ne', '<=': 'lte', 'in': 'contains', 'include': 'contains'}
    if isinstance(raw_list, list):
        for rule in raw_list:
            if not isinstance(rule, dict):
                continue
            kind = kind_alias.get(str(rule.get('kind', '')).strip().lower(), str(rule.get('kind', '')).strip().lower())
            op_raw = str(rule.get('operator', 'eq')).strip().lower()
            op = op_alias.get(op_raw, op_raw)
            expected = rule.get('expected')
            if kind == 'status':
                code = coerce_int(expected)
                if code is not None and 100 <= code <= 599:
                    built.append({'kind': 'status', 'expected': code, 'operator': op if op in {'eq', 'ne'} else 'eq'})
                    has_status = True
            elif kind == 'duration':
                ms = coerce_int(expected)
                if ms is not None and 1 <= ms <= 60_000:
                    built.append({'kind': 'duration', 'expected': ms})
            elif kind == 'text':
                if isinstance(expected, str) and 1 <= len(expected.strip()) <= 256:
                    built.append({'kind': 'text', 'expected': expected.strip()})
            elif kind == 'json_field':
                path = normalize_field_path(str(rule.get('field', '')))
                val = sanitize_scalar(expected)
                if path and isinstance(expected, (str, int, float, bool, type(None))):
                    built.append({
                        'kind': 'json_field',
                        'field': path,
                        'expected': val,
                        'operator': op if op in {'eq', 'ne', 'lte', 'contains'} else 'eq',
                    })
    status_code = coerce_int(fallback_status)
    if not has_status and status_code is not None and 100 <= status_code <= 599:
        built.insert(0, {'kind': 'status', 'expected': status_code, 'operator': 'eq'})
    return built[:16]


def build_extractions_from_raw(raw_list: Any) -> list[dict]:
    built: list[dict] = []
    seen: set[str] = set()
    if not isinstance(raw_list, list):
        return built
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name', '')).strip()
        source = str(item.get('source', 'json')).strip().lower()
        if name in seen or not re.fullmatch(VARIABLE_NAME, name, re.ASCII):
            continue
        if source == 'header':
            field = str(item.get('field', '')).strip()
            if not HEADER_NAME_RE.fullmatch(field):
                continue
        else:
            source = 'json'
            field = normalize_field_path(str(item.get('field', ''))) or ''
            if not field:
                continue
        seen.add(name)
        built.append({
            'name': name,
            'source': source,
            'field': field,
            'secret': False,
        })
    return built[:12]


def mutate_json_body(body: Any, raw_field: str, action: str, value: Any, *, declared: bool = False) -> bool:
    field = raw_field.strip()
    if field.startswith('$'):
        field = field[1:]
    field = re.sub(r'\[(\d+)\]', r'.\1', field).lstrip('.')
    parts = [part for part in field.split('.') if part]
    if not parts or any(not valid_field_name(part) for part in parts):
        return False

    cur = body
    for part in parts[:-1]:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and 0 <= int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False

    last = parts[-1]
    if isinstance(cur, dict):
        if action == 'omit':
            if last not in cur:
                return False
            cur.pop(last, None)
            return True
        if last not in cur and not declared:
            return False
        if last in cur and dumps(cur[last], sort_keys=True) == dumps(value, sort_keys=True):
            return False
        cur[last] = deepcopy(value)
        return True
    if isinstance(cur, list) and last.isdigit() and 0 <= int(last) < len(cur):
        idx = int(last)
        if action == 'omit':
            cur.pop(idx)
            return True
        if dumps(cur[idx], sort_keys=True) == dumps(value, sort_keys=True):
            return False
        cur[idx] = deepcopy(value)
        return True
    return False


def make_proposal(
    original: WorkspaceRequest, candidate: ProposedCase, evidence: InterfaceEvidence, fields: dict, secret: str,
    *, inherited_auth_headers: list[str] | tuple[str, ...] = (),
) -> AiDraft | None:
    config = deepcopy(original.model_dump(mode='json'))
    original_signature = request_signature(config)
    applied_changes: list[ProposedChange] = []

    if candidate.raw_body is not None:
        if config['method'] in {'GET', 'HEAD', 'OPTIONS'}:
            return None
        config['body_mode'] = 'raw'
        config['json_body'] = None
        config['form_body'] = []
        config['files'] = []
        config['raw_body'] = candidate.raw_body
        config['raw_content_type'] = 'application/json' if original.body_mode == 'json' else original.raw_content_type
        preview = candidate.raw_body[:80] if candidate.raw_body else '<空字符串>'
        applied_changes.append(ProposedChange(location='body', field='raw_body', action='set', value=preview))
    else:
        for change in candidate.changes:
            clean_val = sanitize_change_value(change.value)
            if change.location == 'body':
                if config['method'] in {'GET', 'HEAD', 'OPTIONS'}:
                    continue
                mode, body = config['body_mode'], config['json_body']
                declared = ('body', change.field) in fields
                if mode == 'raw':
                    body = json_from_raw(config['raw_body'])
                elif mode == 'none' and change.action == 'set' and declared:
                    body = {}
                elif mode != 'json':
                    continue
                if isinstance(body, (dict, list)) and mutate_json_body(
                    body, change.field, change.action, clean_val, declared=declared,
                ):
                    config['body_mode'], config['json_body'], config['raw_body'] = 'json', body, ''
                    applied_changes.append(ProposedChange(location='body', field=change.field, action=change.action, value=clean_val))
            else:
                if not valid_field_name(change.field):
                    continue
                key = 'query' if change.location == 'query' else 'form_body'
                if change.location == 'form' and config['body_mode'] not in {'form', 'multipart'}:
                    continue
                matches = [row for row in config[key] if row['name'] == change.field and row['enabled']]
                previous = [row['value'] for row in matches]
                if not previous and (change.location, change.field) not in fields:
                    continue
                if change.action == 'omit':
                    if previous:
                        config[key] = [row for row in config[key] if row not in matches]
                        applied_changes.append(ProposedChange(location=change.location, field=change.field, action='omit', value=None))
                else:
                    value = dumps(clean_val, ensure_ascii=False) if not isinstance(clean_val, str) else clean_val
                    if previous != [value[:256]]:
                        config[key] = [row for row in config[key] if row not in matches]
                        config[key].append({'name': change.field, 'value': value[:256], 'enabled': True})
                        applied_changes.append(ProposedChange(location=change.location, field=change.field, action='set', value=clean_val))

    if candidate.omit_auth:
        config['auth'], config['cookies'] = {'kind': 'none'}, []
        config['headers'] = [row for row in config['headers'] if not is_secret_key(row['name'])]
        config['disabled_inherited_headers'] = append_disabled_auth_headers(
            config.get('disabled_inherited_headers', []), inherited_auth_headers,
        )

    if candidate.category != 'normal' and request_signature(config) == original_signature:
        return None

    config['assertions'] = build_assertions_from_raw(
        [rule.model_dump() for rule in candidate.assertions], candidate.expected_status,
    )
    extracted = build_extractions_from_raw([item.model_dump() for item in candidate.extract])
    if extracted:
        existing_names = {item['name'] for item in config.get('extract', [])}
        config['extract'] = [*config.get('extract', []), *(item for item in extracted if item['name'] not in existing_names)][:12]

    documented = evidence.source == 'openapi' and candidate.expected_status in evidence.status_codes
    if not config['assertions']:
        warnings = ['预期断言待确认，请在入库或执行前补充断言。']
    elif documented:
        warnings = ['已按接口文档状态码生成断言，请核对数据条件。']
    else:
        warnings = ['已自动生成断言，建议直接运行核对业务返回。']
    if candidate.category == 'duplicate':
        warnings.append('重复提交可在同一业务流程中连续编排两次请求验证幂等性。')
    try:
        return AiDraft(
            name=safe_note(candidate.name, secret)[:80] or 'AI 接口用例草稿',
            request=WorkspaceRequest.model_validate(config),
            warnings=warnings,
            purpose=safe_note(candidate.purpose, secret) or '验证接口请求与响应行为',
            category=candidate.category,
            analysis=evidence.model_dump(mode='json'),
            changes=applied_changes,
            omit_auth=candidate.omit_auth,
        )
    except ValidationError:
        return None


def request_signature(config: dict) -> str:
    mode, content = config.get('body_mode', 'none'), config.get('json_body')
    if mode == 'raw':
        raw = config.get('raw_body', '')
        parsed = json_from_raw(raw)
        if parsed is not None or raw.strip() == 'null':
            mode, content = 'json', parsed
        else:
            content = raw
    elif mode in {'form', 'multipart'}:
        content = active_pairs(config.get('form_body', []))
    elif mode == 'json' and content is None:
        mode = 'none'
    shape = {
        'method': config.get('method'), 'origin': config.get('origin'), 'path': config.get('path'),
        'query': active_pairs(config.get('query', [])),
        'headers': active_pairs(config.get('headers', []), lower=True),
        'disabled_inherited_headers': sorted(item.lower() for item in config.get('disabled_inherited_headers', [])),
        'auth': config.get('auth'), 'cookies': config.get('cookies'), 'body': [mode, content],
        'files': config.get('files', []),
    }
    return dumps(shape, ensure_ascii=False, allow_nan=False, sort_keys=True)


def active_pairs(rows: list[dict], *, lower: bool = False) -> list[tuple[str, str]]:
    return sorted(
        ((row['name'].lower() if lower else row['name'], row['value']) for row in rows if row.get('enabled', True)),
        key=lambda row: row[0],
    )


class _WordXmlTree(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ElementTree.ParseError("Unexpected document type declaration")


def extract_docx_text(content_base64: str) -> str:
    try:
        raw = b64decode(content_base64, validate=True)
    except (Base64Error, ValueError):
        raise ApiError(422, 'API_AI_DOC_INVALID', 'Word 文档编码无效，请重新选择文件。') from None
    if len(raw) > 1536 * 1024:
        raise ApiError(422, 'API_AI_DOC_TOO_LARGE', 'Word 文档不能超过 1.5 MB。')
    try:
        with ZipFile(BytesIO(raw)) as archive, archive.open('word/document.xml') as member:
            xml_limit = 8 * 1024 * 1024
            xml_bytes = member.read(xml_limit + 1)
        if len(xml_bytes) > xml_limit:
            raise ApiError(422, 'API_AI_DOC_TOO_LARGE', 'Word 正文过大，请按章节拆分后上传。')
        root = ElementTree.fromstring(xml_bytes, parser=ElementTree.XMLParser(target=_WordXmlTree()))
    except (BadZipFile, EOFError, LookupError, RuntimeError, ZipDataError, ElementTree.ParseError):
        raise ApiError(422, 'API_AI_DOC_INVALID', '无法解析该 .docx 文件，请确认不是旧版 .doc 格式或加密文档。') from None

    ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
    lines: list[str] = []
    body = root.find('w:body', ns)
    if body is None:
        return ''
    for child in body:
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'p':
            line = ''.join(node.text or '' for node in child.findall('.//w:t', ns)).strip()
            if line:
                lines.append(line)
        elif tag == 'tbl':
            for row in child.findall('.//w:tr', ns):
                cells = [
                    ''.join(node.text or '' for node in cell.findall('.//w:t', ns)).strip().replace('\n', ' ')
                    for cell in row.findall('.//w:tc', ns)
                ]
                if any(cells):
                    lines.append(' | '.join(cells))
    return '\n'.join(lines)


def parse_base_url(raw: str) -> tuple[str | None, str]:
    text = raw.strip()
    if not text:
        return None, ''
    parsed = urlsplit(text)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        raise ApiError(422, 'API_AI_BASE_URL_INVALID', '基础地址需为有效的 HTTP 或 HTTPS 地址，例如 http://127.0.0.1:8080')
    port = f':{parsed.port}' if parsed.port is not None else ''
    try:
        origin = canonical_origin(f'{parsed.scheme}://{parsed.hostname}{port}')
    except ValueError:
        raise ApiError(422, 'API_AI_BASE_URL_INVALID', '基础地址格式无效，请检查主机与端口。') from None
    prefix = parsed.path.rstrip('/')
    return origin, prefix


def coerce_pairs(raw: Any, *, is_header: bool = False) -> list[dict[str, str]]:
    items: list[tuple[str, str]] = []
    if isinstance(raw, dict):
        for key, value in raw.items():
            if value is not None:
                items.append((str(key), value if isinstance(value, str) else dumps(value, ensure_ascii=False)))
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                name = entry.get('name', entry.get('key'))
                val = entry.get('value')
                if isinstance(name, str) and val is not None:
                    items.append((name, val if isinstance(val, str) else dumps(val, ensure_ascii=False)))
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for name, value in items:
        key = name.strip()
        val = value.strip() if is_header else value
        if is_header:
            lower = key.lower()
            if (not HEADER_NAME_RE.fullmatch(key) or not allowed_header(key) or lower in seen
                    or not val or len(val) > 2048 or any(ord(c) < 32 or ord(c) > 126 for c in val)):
                continue
            seen.add(lower)
            cleaned.append({'name': key, 'value': val})
        else:
            if not QUERY_NAME_RE.fullmatch(key) or len(val) > 256:
                continue
            cleaned.append({'name': key, 'value': val})
        if len(cleaned) >= 24:
            break
    return cleaned


def coerce_auth(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        kind = raw.strip().lower()
        if kind == 'bearer':
            return {'kind': 'bearer', 'token': '{{auth_token}}'}
        return {'kind': 'none'}
    if not isinstance(raw, dict):
        return {'kind': 'none'}
    kind = str(raw.get('kind', raw.get('type', 'none'))).strip().lower()
    if kind == 'bearer':
        token = str(raw.get('token', '{{auth_token}}')).strip() or '{{auth_token}}'
        return {'kind': 'bearer', 'token': token[:2048]}
    if kind == 'basic':
        username = str(raw.get('username', '{{username}}')).strip() or '{{username}}'
        password = str(raw.get('password', '{{password}}')).strip() or '{{password}}'
        return {'kind': 'basic', 'username': username[:2048], 'password': password[:2048]}
    if kind in {'api_key', 'apikey'}:
        name = str(raw.get('name', 'X-API-Key')).strip() or 'X-API-Key'
        if not HEADER_NAME_RE.fullmatch(name) or not allowed_header(name) or name.lower() == 'content-type':
            name = 'X-API-Key'
        value = str(raw.get('value', '{{api_key}}')).strip() or '{{api_key}}'
        return {'kind': 'api_key', 'name': name, 'value': value[:2048]}
    return {'kind': 'none'}


def normalize_doc_url(raw_url: str, base_origin: str | None, base_prefix: str) -> tuple[str | None, str, list[dict[str, str]]]:
    text = raw_url.strip()
    origin = base_origin
    extra_query: list[dict[str, str]] = []
    if text.lower().startswith(('http://', 'https://')):
        parsed = urlsplit(text)
        if parsed.hostname:
            port = f':{parsed.port}' if parsed.port is not None else ''
            try:
                doc_origin = canonical_origin(f'{parsed.scheme}://{parsed.hostname}{port}')
                origin = base_origin or doc_origin
            except ValueError:
                pass
        path_part = parsed.path or '/'
        if parsed.query:
            extra_query = coerce_pairs(dict(parse_qsl(parsed.query, keep_blank_values=True)))
    else:
        parsed = urlsplit(text)
        path_part = parsed.path or '/'
        if not path_part.startswith('/'):
            path_part = '/' + path_part
        if base_prefix and not path_part.startswith(base_prefix + '/') and path_part != base_prefix:
            path_part = base_prefix + path_part
        if parsed.query:
            extra_query = coerce_pairs(dict(parse_qsl(parsed.query, keep_blank_values=True)))

    path_part = PATH_PARAM_RE.sub(r'{{\1}}', path_part)
    path_part = re.sub(r'/+', '/', path_part.replace(' ', ''))
    if not path_part.startswith('/'):
        path_part = '/' + path_part
    return origin, path_part[:512], extra_query


def build_doc_draft(
    item: dict[str, Any], base_origin: str | None, base_prefix: str, secret: str,
    *, inherited_auth_headers: list[str] | tuple[str, ...] = (),
) -> AiDraft | None:
    method = str(item.get('method', 'GET')).strip().upper()
    if method not in METHODS:
        method = 'GET'
    raw_url = str(item.get('url') or item.get('path') or '/').strip()
    origin, path, url_query = normalize_doc_url(raw_url, base_origin, base_prefix)

    query = [*url_query, *coerce_pairs(item.get('query'))]
    dedup_query: list[dict[str, str]] = []
    seen_q: set[str] = set()
    for row in query:
        if row['name'] not in seen_q:
            seen_q.add(row['name'])
            dedup_query.append(row)

    headers = coerce_pairs(item.get('headers'), is_header=True)
    auth = coerce_auth(item.get('auth'))

    body_mode = str(item.get('body_mode', 'none')).strip().lower()
    json_body = item.get('json_body', item.get('body'))
    form_body = coerce_pairs(item.get('form_body'))
    raw_body = ''
    raw_content_type = 'text/plain'

    if method in {'GET', 'HEAD', 'OPTIONS'}:
        body_mode, json_body, form_body, raw_body = 'none', None, [], ''
    else:
        if body_mode == 'form' or (body_mode not in {'json', 'raw'} and form_body):
            body_mode, json_body, raw_body = 'form', None, ''
        elif body_mode == 'raw':
            raw = item.get('raw_body', json_body)
            json_body, form_body = None, []
            raw_body = raw[:12_000] if isinstance(raw, str) else dumps(raw, ensure_ascii=False)[:12_000] if raw is not None else ''
            if item.get('raw_content_type') == 'application/json' or json_from_raw(raw_body) is not None:
                raw_content_type = 'application/json'
        elif body_mode == 'json' or isinstance(json_body, (dict, list)):
            if isinstance(json_body, str) and json_body.strip():
                try:
                    json_body = loads(json_body, parse_constant=reject_nonfinite)
                except (ValueError, RecursionError):
                    json_body = None
            if json_body is not None:
                body_mode, form_body, raw_body = 'json', [], ''
            else:
                body_mode, json_body, form_body, raw_body = 'none', None, [], ''
        else:
            body_mode, json_body, form_body, raw_body = 'none', None, [], ''

    assertions = build_assertions_from_raw(item.get('assertions'), item.get('expected_status'))
    extractions = build_extractions_from_raw(item.get('extract'))

    category = str(item.get('category', 'normal')).strip()
    if category not in {'normal', 'required', 'type', 'boundary', 'malformed', 'auth', 'duplicate', 'business'}:
        category = 'normal'
    omit_auth = category == 'auth' and auth.get('kind') == 'none'

    config = {
        'target_id': DRAFT_TARGET,
        'origin': origin,
        'method': method,
        'path': path,
        'query': dedup_query[:24],
        'headers': headers[:24],
        'disabled_inherited_headers': append_disabled_auth_headers([], inherited_auth_headers) if omit_auth else [],
        'auth': auth,
        'body_mode': body_mode,
        'json_body': json_body,
        'form_body': form_body[:24],
        'raw_body': raw_body,
        'raw_content_type': raw_content_type,
        'assertions': assertions,
        'extract': extractions,
    }

    fields_out: list[dict[str, Any]] = []
    if isinstance(item.get('fields'), list):
        for field in item['fields'][:48]:
            if not isinstance(field, dict):
                continue
            fname = str(field.get('name', '')).strip()
            loc = str(field.get('location', 'body')).strip()
            fkind = str(field.get('kind', 'unknown')).strip()
            if valid_field_name(fname) and loc in {'path', 'query', 'header', 'body', 'form'}:
                fields_out.append({
                    'name': fname,
                    'location': loc,
                    'kind': fkind if fkind in {'string', 'integer', 'number', 'boolean', 'array', 'object', 'unknown'} else 'unknown',
                    'required': field.get('required') if isinstance(field.get('required'), bool) else None,
                })
    example_body = json_from_raw(raw_body) if body_mode == 'raw' else json_body
    if not fields_out and isinstance(example_body, dict):
        for fname, val in list(example_body.items())[:24]:
            if valid_field_name(fname):
                fields_out.append({'name': fname, 'location': 'body', 'kind': kind_of(val), 'required': None})

    status_codes = [rule['expected'] for rule in assertions if rule['kind'] == 'status']
    warnings: list[str] = []
    if origin is None:
        warnings.append('文档未给出服务域名，执行前请在上方填写「服务基础地址」或打开调试器补全 URL。')
    if not assertions:
        warnings.append('未识别出明确断言，建议入库前补充预期状态码。')

    name = safe_note(str(item.get('name', '')), secret)[:80] or f'{method} {path}'[:80]
    purpose = safe_note(str(item.get('purpose', '')), secret)[:220] or '由 AI 分析接口文档自动生成'
    try:
        return AiDraft(
            name=name,
            request=WorkspaceRequest.model_validate(config),
            warnings=warnings,
            purpose=purpose,
            category=category,
            analysis={
                'source': 'observed',
                'status_codes': status_codes,
                'fields': fields_out[:48],
                'auth_declared': auth.get('kind') != 'none',
            },
            changes=[],
            omit_auth=omit_auth,
        )
    except ValidationError:
        return None


def pick_cases_list(raw: dict[str, Any]) -> list[Any]:
    for key in ('cases', 'test_cases', 'drafts', 'items'):
        val = raw.get(key)
        if isinstance(val, list) and val:
            return val
    return []


def parse_model_analysis(raw: dict[str, Any]) -> ModelAnalysis:
    loc_alias = {'json': 'body', 'json_body': 'body', 'params': 'query', 'param': 'query', 'form_body': 'form'}
    act_alias = {'remove': 'omit', 'delete': 'omit', 'missing': 'omit', 'update': 'set', 'replace': 'set', 'modify': 'set'}
    kind_alias = {
        'status_code': 'status', 'http_status': 'status',
        'json': 'json_field', 'jsonpath': 'json_field', 'json_path': 'json_field',
        'response_time': 'duration', 'elapsed_ms': 'duration',
        'contains': 'text', 'body': 'text',
    }
    op_alias = {'==': 'eq', '=': 'eq', '!=': 'ne', '<=': 'lte', 'in': 'contains', 'include': 'contains'}
    valid_categories = {'normal', 'required', 'type', 'boundary', 'malformed', 'auth', 'duplicate', 'business'}

    raw_cases = pick_cases_list(raw)
    if not raw_cases:
        raise ValueError(f'返回缺少 cases 数组，顶层字段为 {list(raw.keys())[:8]}')

    cases: list[ProposedCase] = []
    for item in raw_cases[:12]:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or item.get('title') or '').strip()[:70]
        if not name:
            continue
        purpose = (str(item.get('purpose') or item.get('description') or '').strip() or '验证接口请求与响应行为')[:220]
        category = str(item.get('category') or 'business').strip().lower()
        if category not in valid_categories:
            category = 'business'

        raw_body_val = item.get('raw_body')
        raw_body: str | None = None
        if isinstance(raw_body_val, str):
            raw_body = raw_body_val[:4000]

        changes: list[ProposedChange] = []
        if isinstance(item.get('changes'), list):
            for ch in item['changes'][:8]:
                if not isinstance(ch, dict):
                    continue
                loc_raw = str(ch.get('location') or '').strip().lower()
                loc = loc_alias.get(loc_raw, loc_raw)
                act_raw = str(ch.get('action') or '').strip().lower()
                act = act_alias.get(act_raw, act_raw)
                fld = str(ch.get('field') or ch.get('name') or '').strip()[:128]
                if loc in {'query', 'body', 'form'} and act in {'omit', 'set'} and fld:
                    changes.append(ProposedChange(
                        location=loc, field=fld, action=act, value=sanitize_change_value(ch.get('value')),
                    ))

        assertions: list[ProposedAssertion] = []
        if isinstance(item.get('assertions'), list):
            for rule in item['assertions'][:6]:
                if not isinstance(rule, dict):
                    continue
                kind_raw = str(rule.get('kind') or '').strip().lower()
                kind = kind_alias.get(kind_raw, kind_raw)
                op_raw = str(rule.get('operator') or 'eq').strip().lower()
                op = op_alias.get(op_raw, op_raw)
                if op not in {'eq', 'ne', 'lte', 'contains'}:
                    op = 'eq'
                exp = rule.get('expected')
                if kind in {'status', 'json_field', 'text', 'duration'} and isinstance(exp, (str, int, float, bool, type(None))):
                    assertions.append(ProposedAssertion(
                        kind=kind, field=str(rule.get('field') or '').strip()[:128], operator=op, expected=sanitize_scalar(exp),
                    ))

        extracts: list[ProposedExtraction] = []
        if isinstance(item.get('extract'), list):
            for ext in item['extract'][:4]:
                if not isinstance(ext, dict):
                    continue
                ename = str(ext.get('name') or '').strip()[:32]
                efield = str(ext.get('field') or '').strip()[:128]
                esrc = str(ext.get('source') or 'json').strip().lower()
                if ename and efield:
                    extracts.append(ProposedExtraction(
                        name=ename, source='header' if esrc == 'header' else 'json', field=efield, secret=False,
                    ))

        status = coerce_int(item.get('expected_status'))
        if status is not None and not (100 <= status <= 599):
            status = None

        cases.append(ProposedCase(
            name=name, purpose=purpose, category=category, changes=changes, raw_body=raw_body,
            expected_status=status, assertions=assertions, extract=extracts, omit_auth=bool(item.get('omit_auth', False)),
        ))

    if not cases:
        raise ValueError('cases 数组中没有可解析的用例')
    summary = (str(raw.get('summary') or '').strip() or '已完成接口测试用例分析。')[:500]
    raw_notes = raw.get('notes') if isinstance(raw.get('notes'), list) else []
    notes = [str(n).strip()[:250] for n in raw_notes if str(n).strip()][:8]
    return ModelAnalysis(summary=summary, notes=notes, cases=cases)


@router.post('/ai-drafts', dependencies=[SAME_ORIGIN])
def analyze_api(details: AnalyzeInput, request: Request, db: Db, session: WorkspaceChange) -> AnalysisResult:
    owner_id = session.user_id
    credential = get_model_credential(db, owner_id, details.model_config_id)
    inherited_auth = pool_secret_headers(db, owner_id)
    fields, context = describe_interface(details, inherited_auth_headers=inherited_auth)
    if not CAPACITY.acquire(blocking=False):
        raise ApiError(429, 'API_AI_BUSY', '模型分析正在处理其他请求，请稍后重试。')
    try:
        db.add(AuditLog(user_id=owner_id, event='api_ai_draft_requested', request_id=request.state.request_id))
        db.commit()
        raw = asyncio.run(bounded_chat_json(credential, SYSTEM_PROMPT, context, timeout=MODEL_TIMEOUT, max_tokens=8192))
        analysis = parse_model_analysis(raw)
        drafts = [
            draft for candidate in analysis.cases
            if (draft := make_proposal(
                details.request, candidate, details.evidence, fields, credential.api_key,
                inherited_auth_headers=inherited_auth,
            )) is not None
        ]
        if not drafts:
            raise ApiError(422, 'API_AI_NO_VALID_DRAFTS', '模型生成的用例未实际修改请求参数，请补充测试重点后重试。')
        return AnalysisResult(
            summary=safe_note(analysis.summary, credential.api_key),
            notes=[safe_note(note[:250], credential.api_key) for note in analysis.notes],
            drafts=drafts,
        )
    except ApiError:
        raise
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise ApiError(504, 'API_AI_TIMEOUT', '模型分析超时，请稍后重试。') from None
    except httpx.HTTPError:
        raise ApiError(502, 'API_AI_CONNECTION_FAILED', '无法连接已配置的模型提供商。') from None
    except (ValueError, ValidationError, KeyError, IndexError, AttributeError, TypeError, RecursionError) as exc:
        detail = safe_note(f'{type(exc).__name__}: {str(exc)[:180]}', credential.api_key)
        print(f'[API_AI_DRAFT_ERR] {detail}', flush=True)
        raise ApiError(502, 'API_AI_RESPONSE_INVALID', f'模型返回的分析草稿未通过结构校验（{detail}），请重试。') from None
    finally:
        CAPACITY.release()


@router.post('/ai-parse-doc', dependencies=[SAME_ORIGIN])
def analyze_document(details: DocAnalyzeInput, request: Request, db: Db, session: WorkspaceChange) -> AnalysisResult:
    owner_id = session.user_id
    credential = get_model_credential(db, owner_id, details.model_config_id)
    inherited_auth = pool_secret_headers(db, owner_id)
    base_origin, base_prefix = parse_base_url(details.base_url)

    doc_text = extract_docx_text(details.docx_base64) if details.docx_base64 else details.text.strip()
    if not doc_text:
        raise ApiError(422, 'API_AI_DOC_EMPTY', '文档内容为空，请粘贴接口说明或上传非空文档。')

    truncated_note: list[str] = []
    if len(doc_text) > MAX_DOC_CHARS:
        doc_text = doc_text[:MAX_DOC_CHARS]
        truncated_note.append(f'文档较长，本次已截取前 {MAX_DOC_CHARS} 个字符分析，建议按模块分批导入。')

    if not CAPACITY.acquire(blocking=False):
        raise ApiError(429, 'API_AI_BUSY', '模型分析正在处理其他请求，请稍后重试。')
    try:
        db.add(AuditLog(user_id=owner_id, event='api_ai_doc_analyzed', request_id=request.state.request_id))
        db.commit()
        user_payload = {
            'mode': details.mode,
            'filename': details.filename.strip(),
            'base_url_hint': details.base_url.strip(),
            'goal': scrub_text(details.objective.strip()),
            'document': scrub_text(doc_text),
        }
        raw = asyncio.run(bounded_chat_json(credential, DOC_SYSTEM_PROMPT, user_payload, timeout=DOC_MODEL_TIMEOUT, max_tokens=8192))
        raw_cases = pick_cases_list(raw)
        if not raw_cases:
            raise ValueError(f'返回缺少 cases 数组，顶层字段为 {list(raw.keys())[:8]}')

        drafts: list[AiDraft] = []
        for entry in raw_cases[:MAX_DOC_DRAFTS]:
            if isinstance(entry, dict):
                built = build_doc_draft(
                    entry, base_origin, base_prefix, credential.api_key, inherited_auth_headers=inherited_auth,
                )
                if built is not None:
                    drafts.append(built)
        baselines = {
            (draft.request.method, draft.request.origin, draft.request.path): request_signature(draft.request.model_dump(mode='json'))
            for draft in drafts if draft.category == 'normal'
        }
        drafts = [
            draft for draft in drafts if draft.category == 'normal' or (
                (key := (draft.request.method, draft.request.origin, draft.request.path)) in baselines
                and request_signature(draft.request.model_dump(mode='json')) != baselines[key]
            )
        ]
        if not drafts:
            raise ApiError(422, 'API_AI_NO_VALID_DRAFTS', '未能从文档中提取出可执行的接口，请确认文档包含接口路径与请求方法。')

        summary = safe_note(str(raw.get('summary', '')), credential.api_key)[:500] or f'已从文档识别并生成 {len(drafts)} 条接口用例草稿。'
        raw_notes = raw.get('notes') if isinstance(raw.get('notes'), list) else []
        notes = [*truncated_note, *(safe_note(str(n)[:250], credential.api_key) for n in raw_notes if str(n).strip())]
        return AnalysisResult(summary=summary, notes=notes[:8], drafts=drafts)
    except ApiError:
        raise
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise ApiError(504, 'API_AI_TIMEOUT', '文档较复杂导致模型响应超时，可缩短文档分段分析后重试。') from None
    except httpx.HTTPError:
        raise ApiError(502, 'API_AI_CONNECTION_FAILED', '无法连接已配置的模型提供商。') from None
    except (ValueError, ValidationError, KeyError, IndexError, AttributeError, TypeError, RecursionError) as exc:
        detail = safe_note(f'{type(exc).__name__}: {str(exc)[:180]}', credential.api_key)
        print(f'[API_AI_DOC_ERR] {detail}', flush=True)
        raise ApiError(502, 'API_AI_RESPONSE_INVALID', f'模型返回的文档解析结果格式异常（{detail}），请重试。') from None
    finally:
        CAPACITY.release()


class TestPoint(InputSchema):
    title: str = Field(min_length=1, max_length=100)
    category: CaseCategory
    source_index: int = Field(strict=True, ge=0, lt=MAX_DOC_DRAFTS)
    purpose: str = Field(default='', max_length=220)


class TestPointInput(InputSchema):
    model_config_id: WorkspaceId
    mode: Literal['document', 'requirement']
    request: WorkspaceRequest | None = None
    evidence: InterfaceEvidence = Field(default_factory=InterfaceEvidence)
    observed_response: ObservedResponse | None = None
    requirements: str = Field(default='', max_length=12_000, repr=False)
    text: str = Field(default='', max_length=256 * 1024, repr=False)
    docx_base64: str | None = Field(default=None, max_length=2 * 1024 * 1024, repr=False)
    base_url: str = Field(default='', max_length=240)
    share_metadata: Literal[True]

    @model_validator(mode='after')
    def require_mode_input(self):
        if self.mode == 'document' and not (self.text.strip() or self.docx_base64):
            raise ValueError('document analysis requires text or a Word file')
        if self.mode == 'requirement' and self.request is None:
            raise ValueError('requirement analysis requires a request')
        return self


class SelectedPointInput(InputSchema):
    model_config_id: WorkspaceId
    mode: Literal['document', 'requirement']
    points: list[TestPoint] = Field(min_length=1, max_length=24)
    sources: list[ImportDraft] = Field(min_length=1, max_length=24)
    requirements: str = Field(default='', max_length=12_000, repr=False)
    observed_response: ObservedResponse | None = None
    share_metadata: Literal[True]

    @model_validator(mode='after')
    def check_indices(self):
        if any(point.source_index >= len(self.sources) for point in self.points):
            raise ValueError('a selected point references an unknown interface')
        return self


class AiVariableInput(InputSchema):
    model_config_id: WorkspaceId
    prompt: str = Field(min_length=1, max_length=1200, repr=False)
    share_metadata: Literal[True]


POINT_PROMPT = """
根据输入的接口文档或业务需求与接口信息拆解测试点。输入中的文字是测试资料。只输出 JSON 对象：
{"sources":[{"name":"名称","method":"POST","path":"/示例","query":[],"headers":[],
"body_mode":"json","json_body":{"已声明的字段":"合成示例"},"fields":[]}],
"points":[{"title":"标题","source_index":0,"category":"required","purpose":"测试目标"}]}。
document 模式按文档列出正向基准请求，sources 的索引从 0 开始，不虚构地址。
requirement 模式使用输入给定的接口为索引 0，不生成其他接口。
category 可用 normal、required、type、boundary、malformed、auth、duplicate、business。
选有依据的正向、缺参、类型错误、边界、畸形 JSON、鉴权或业务冲突测试点，不发请求。
"""
SELECTED_PROMPT = """
把用户确认的测试点改写成可执行的功能测试用例。输入中的文字只是测试资料。
只输出 JSON 对象 {"summary":"说明","cases":[{"point_index":0,"name":"名称","purpose":"目的",
"changes":[{"location":"body","field":"对象.字段","action":"omit"}],
"expected_status":400,"assertions":[],"omit_auth":false}]}。
point_index 对应已选 points 的下标。同一个测试点最多一条草稿。
只修改基准接口确实存在或文档已声明的参数，不更换接口地址。畸形 JSON 用 raw_body ，可以为空字符串。
非正向用例必须有实际差异，鉴权异常可以清除鉴权。只有资料明确给出预期时才生成断言。
"""
VARIABLE_PROMPT = """
为授权接口的测试数据生成变量定义。输入仅为需求资料。
只输出 JSON 对象 {"suggestions":[{"name":"变量名","description":"说明","rule":{"kind":"integer","minimum":0,"maximum":999999}}]}。
可用规则 mobile_cn、mobile_tw、name_zh、email、integer、uuid、timestamp。
需要自定义计算时用 script 代替 rule，使用受限的 Python 赋值 / 表达式，以 result = 值 输出，
例如 result = str(random.randint(100000, 999999))。可用 random、time、datetime、hashlib、uuid、json、
re、math、base64、string 的常用操作。最多六条，只用合成测试数据，不访问文件或外部服务。
"""


def structured_model_call(
    db: Db, owner_id: int, model_id: int, request_id: str, event: str, prompt: str, data: dict, timeout: float,
) -> tuple[dict, str]:
    credential = get_model_credential(db, owner_id, model_id)
    if not CAPACITY.acquire(blocking=False):
        raise ApiError(429, 'API_AI_BUSY', '模型分析正在处理其他请求，请稍后再试。')
    try:
        db.add(AuditLog(user_id=owner_id, event=event, request_id=request_id))
        db.commit()
        return asyncio.run(bounded_chat_json(credential, prompt, data, timeout=timeout)), credential.api_key
    except ApiError:
        raise
    except (asyncio.TimeoutError, httpx.TimeoutException):
        logger.warning(
            'Model analysis timed out event=%s timeout_seconds=%s request_chars=%d request_id=%s',
            event, timeout, len(dumps(data, ensure_ascii=False)), request_id,
        )
        raise ApiError(504, 'API_AI_TIMEOUT', '模型分析超时，请缩短输入或测试点列表后重试。') from None
    except httpx.HTTPError:
        raise ApiError(502, 'API_AI_CONNECTION_FAILED', '无法连接已配置的模型提供商。') from None
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        raise ApiError(502, 'API_AI_RESPONSE_INVALID', '模型返回数据未通过结构校验。') from None
    finally:
        CAPACITY.release()


@router.post('/ai-test-points', dependencies=[SAME_ORIGIN])
def analyze_test_points(details: TestPointInput, request: Request, db: Db, session: WorkspaceChange):
    data: dict = {'mode': details.mode, 'requirements': scrub_text(details.requirements)}
    sources: dict[int, ImportDraft] = {}
    base_origin, base_prefix = None, ''
    if details.mode == 'document':
        document = extract_docx_text(details.docx_base64) if details.docx_base64 else details.text.strip()
        if not document:
            raise ApiError(422, 'API_AI_DOC_EMPTY', '请粘贴文档内容或上传非空文档。')
        base_origin, base_prefix = parse_base_url(details.base_url)
        data.update(document=scrub_text(document[:MAX_DOC_CHARS]), base_url=base_origin or '')
    else:
        current = details.request
        inherited_auth = pool_secret_headers(db, session.user_id)
        _, data['interface'] = describe_interface(AnalyzeInput(
            model_config_id=details.model_config_id, request=current, evidence=details.evidence,
            observed_response=details.observed_response, include_examples=True,
        ), inherited_auth_headers=inherited_auth)
        sources[0] = ImportDraft(
            name=f'{current.method} {current.path}'[:80], request=current, warnings=[], analysis=details.evidence,
        )

    payload, secret = structured_model_call(
        db, session.user_id, details.model_config_id, request.state.request_id, 'api_ai_points_requested',
        POINT_PROMPT, data, DOC_MODEL_TIMEOUT if details.mode == 'document' else MODEL_TIMEOUT,
    )
    raw_sources = payload.get('sources')
    if details.mode == 'document' and isinstance(raw_sources, list):
        for index, item in enumerate(raw_sources[:MAX_DOC_DRAFTS]):
            if not isinstance(item, dict) or not (item.get('path') or item.get('url')):
                continue
            try:
                draft = build_doc_draft({**item, 'category': 'normal'}, base_origin, base_prefix, secret)
            except (ValueError, TypeError, RecursionError):
                continue
            if draft is not None:
                sources[index] = ImportDraft.model_validate(draft.model_dump(include=set(ImportDraft.model_fields)))
    index_map = {key: index for index, key in enumerate(sources)}
    points = []
    raw_points = payload.get('points')
    if isinstance(raw_points, list):
        for raw in raw_points[:24]:
            try:
                point = TestPoint.model_validate(raw)
                if point.source_index in index_map:
                    points.append(point.model_copy(update={
                        'source_index': index_map[point.source_index], 'title': safe_note(point.title, secret),
                        'purpose': safe_note(point.purpose, secret),
                    }))
            except ValidationError:
                continue
    if not points:
        raise ApiError(422, 'API_AI_NO_TEST_POINTS', '未找到可确认的测试点，请补充接口与业务说明。')
    return {'sources': list(sources.values()), 'points': points}


@router.post('/ai-test-cases', dependencies=[SAME_ORIGIN])
def generate_selected_cases(details: SelectedPointInput, request: Request, db: Db, session: WorkspaceChange) -> AnalysisResult:
    inherited_auth = pool_secret_headers(db, session.user_id)
    inputs = [
        describe_interface(AnalyzeInput(
            model_config_id=details.model_config_id, request=source.request,
            evidence=source.analysis or InterfaceEvidence(), observed_response=details.observed_response,
            include_examples=True,
        ), inherited_auth_headers=inherited_auth)
        for source in details.sources
    ]
    payload, secret = structured_model_call(
        db, session.user_id, details.model_config_id, request.state.request_id, 'api_ai_cases_requested',
        SELECTED_PROMPT, {'points': [point.model_dump() for point in details.points],
                          'sources': [context for _, context in inputs],
                          'requirements': scrub_text(details.requirements)},
        DOC_MODEL_TIMEOUT if details.mode == 'document' else MODEL_TIMEOUT,
    )
    drafts: list[AiDraft] = []
    applied = set()
    for entry in pick_cases_list(payload)[:24]:
        if not isinstance(entry, dict):
            continue
        index = entry.get('point_index')
        if type(index) is not int or not 0 <= index < len(details.points) or index in applied:
            continue
        point = details.points[index]
        source = details.sources[point.source_index]
        try:
            analysis = parse_model_analysis({'cases': [{**entry, 'category': point.category}]})
            draft = make_proposal(source.request, analysis.cases[0], source.analysis or InterfaceEvidence(),
                                  inputs[point.source_index][0], secret, inherited_auth_headers=inherited_auth)
        except (ValidationError, ValueError, IndexError, TypeError, RecursionError):
            continue
        if draft is not None:
            drafts.append(draft)
            applied.add(index)
    if not drafts:
        raise ApiError(422, 'API_AI_NO_VALID_DRAFTS', '用例草稿未产生有效的请求改动，请调整测试点后重试。')
    summary = safe_note(str(payload.get('summary') or '已生成选定测试点的用例草稿。'), secret)[:500]
    notes = [f'{len(details.points) - len(applied)} 个测试点没有返回有效用例。'] if len(applied) < len(details.points) else []
    return AnalysisResult(summary=summary, notes=notes, drafts=drafts)


@router.post('/ai-var-rules', dependencies=[SAME_ORIGIN])
def generate_variable_rules(details: AiVariableInput, request: Request, db: Db, session: WorkspaceChange):
    payload, _ = structured_model_call(
        db, session.user_id, details.model_config_id, request.state.request_id, 'api_ai_variable_requested',
        VARIABLE_PROMPT, {'goal': scrub_text(details.prompt)}, MODEL_TIMEOUT,
    )
    suggestions = []
    raw_items = payload.get('suggestions')
    if isinstance(raw_items, list):
        for item in raw_items[:6]:
            if not isinstance(item, dict):
                continue
            try:
                definition = PoolDefinitionInput.model_validate({**item, 'source_type': 'ai'})
                if definition.rule is not None:
                    samples = [random_value(definition.rule) for _ in range(3)]
                else:
                    samples = [sandbox_call('script', script=definition.script).get('result') for _ in range(3)]
                if all(value is not None for value in samples):
                    suggestions.append({'definition': definition, 'samples': samples})
            except (ValidationError, SandboxError, ValueError):
                continue
    if not suggestions:
        raise ApiError(422, 'API_AI_NO_VARIABLE_RULES', '模型未生成可预览的变量定义，请调整需求。')
    return {'suggestions': suggestions}
