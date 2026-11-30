import asyncio
from base64 import b64decode
from binascii import Error as Base64Error
from io import BytesIO
from json import dumps, loads
import re
from threading import BoundedSemaphore
from typing import Any, Literal
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import httpx
from fastapi import APIRouter, Request
from pydantic import Field, ValidationError

from .ai_config import ModelCredential, get_model_credential
from .api import ApiError, Db, SAME_ORIGIN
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
CHAT_URLS = {
    'openai': 'https://api.openai.com/v1/chat/completions',
    'deepseek': 'https://api.deepseek.com/chat/completions',
}
CAPACITY = BoundedSemaphore(2)
MODEL_TIMEOUT = 45
DOC_MODEL_TIMEOUT = 75
MAX_PROVIDER_BYTES = 256 * 1024
MAX_DOC_CHARS = 24_000
MAX_DOC_DRAFTS = 24
METHODS = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}
JSON_FENCE = re.compile(r'^\s*```(?:json)?\s*(.*?)\s*```\s*$', re.DOTALL | re.IGNORECASE)
HEADER_NAME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,63}$', re.ASCII)
QUERY_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_.-]{0,63}$', re.ASCII)
PATH_PARAM_RE = re.compile(r'(?<!\{)\{([A-Za-z_][A-Za-z0-9_]{0,31})\}(?!\})')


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
    field: str = Field(min_length=1, max_length=64)
    action: Literal['omit', 'set']
    value: JsonScalar = None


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
    category: Literal['normal', 'required', 'type', 'boundary', 'auth', 'duplicate', 'business']
    changes: list[ProposedChange] = Field(default_factory=list, max_length=6)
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
    return None


def redact_response_body(body: str) -> str:
    text = body.strip()
    if not text:
        return ''
    try:
        parsed = loads(text, parse_constant=reject_nonfinite)
    except (ValueError, RecursionError):
        return text[:800]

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


def describe_interface(details: AnalyzeInput):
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
    if isinstance(request.json_body, dict):
        for name, value in request.json_body.items():
            if valid_field_name(name):
                fields.setdefault(('body', name), FieldDescription(location='body', name=name, kind=kind_of(value)))
                sample = safe_sample(name, value)
                if sample is not None:
                    samples['body'][name] = sample

    context: dict = {
        'method': request.method, 'path': request.path, 'body_type': request.body_mode, 'source': details.evidence.source,
        'status_codes': sorted({code for code in details.evidence.status_codes if 100 <= code <= 599}),
        'auth_configured': request.auth.kind != 'none' or bool(request.cookies) or details.evidence.auth_declared,
        'field_descriptions': [field.model_dump(exclude_none=True) for field in list(fields.values())[:48]],
        'sample_params': {key: val for key, val in samples.items() if val},
        'goal': details.objective.strip(),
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
你是企业级接口自动化测试设计工程师。根据输入的接口方法、路径、参数结构、示例值、鉴权状态、最近一次真实响应样本（如有）以及测试重点，设计可直接用于自动化回归的测试用例草稿，全部使用中文并严格按 JSON 输出。

设计维度（按接口实际参数与场景挑选 5–10 条，避免凑数重复）：
1. normal：正常正向请求（保留合法参数，验证响应码、关键业务字段和合理耗时）；
2. required：针对关键必填字段逐一缺失（action="omit"）或置空字符串（""）；
3. type：传入错误数据类型或非法格式（例如数字传文本、邮箱缺@、错误密码）；
4. boundary：边界值检查（0、负数、空值、超长字符串等）；
5. auth：如果接口需要鉴权，增加一条 omit_auth=true 验证未授权拒绝；
6. duplicate / business：重复提交、状态冲突或典型业务规则校验。

输出字段规范：
- changes 仅操作 query、body、form 三类位置，action 为 "omit" 或 "set"，value 为普通 JSON 标量。正常用例 changes 可为空数组 []。
- assertions 数组支持四类断言：
  1) {"kind":"status","operator":"eq","expected":200}（支持 eq/ne）；
  2) {"kind":"json_field","field":"data.code","operator":"eq","expected":0}（支持 eq/ne/lte/contains，field 用点号路径）；
  3) {"kind":"text","expected":"关键字"}（检查响应体包含该文本）；
  4) {"kind":"duration","expected":2000}（耗时上限毫秒）。
  若输入包含 observed_response，请优先结合真实响应字段设计 json_field 或 text 断言。
- extract 数组（可选，仅正向用例在响应包含 token/id 等可复用字段时填写）：
  [{"name":"access_token","source":"json","field":"data.token","secret":true}]。
- 不要输出代码、脚本、攻击载荷或真实密钥。不确定的业务状态码在 notes 里提醒测试人员核对。

严格返回如下 JSON 结构：
{"summary":"接口职责与测试覆盖策略摘要","notes":["需人工核对的业务规则"],"cases":[{"name":"正常请求验证","purpose":"校验合法参数返回成功与核心字段","category":"normal","changes":[],"expected_status":200,"assertions":[{"kind":"status","operator":"eq","expected":200},{"kind":"duration","expected":3000}],"extract":[],"omit_auth":false}]}
""".strip()


DOC_SYSTEM_PROMPT = """
你是企业级接口自动化测试分析工程师。用户会提供任意格式的接口文档（可能是 Markdown、纯文本、表格复制、YAML、OpenAPI/Swagger 片段、Word 提取文本、需求说明等）。
请仔细阅读文档内容，识别出其中所有接口，并按指定模式生成可直接运行的接口自动化测试用例草稿，全部使用中文并严格返回 JSON。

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
    {"name": "auth_token", "source": "json", "field": "data.token", "secret": true}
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


async def chat_json(
    credential: ModelCredential,
    system_prompt: str,
    user_payload: dict,
    *,
    timeout: float = MODEL_TIMEOUT,
    max_tokens: int = 4096,
) -> dict[str, Any]:
    payload = {
        'model': credential.model_id,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': dumps(user_payload, ensure_ascii=False, allow_nan=False)},
        ],
        'response_format': {'type': 'json_object'},
    }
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
                raise ApiError(502, 'API_AI_PROVIDER_ERROR', '模型服务未返回可用的 JSON 草稿。请核对模型与接口能力。')
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > MAX_PROVIDER_BYTES:
                    raise ValueError('model response over size limit')
                data.extend(chunk)
    document = loads(data, parse_constant=reject_nonfinite)
    choice = document['choices'][0]
    if choice.get('finish_reason') not in {'stop', None}:
        raise ValueError('incomplete model output')
    content = str(choice['message']['content']).strip()
    fenced = JSON_FENCE.match(content)
    if fenced:
        content = fenced.group(1)
    parsed = loads(content, parse_constant=reject_nonfinite)
    if not isinstance(parsed, dict):
        raise ValueError('expected a JSON object from model')
    return parsed


async def bounded_chat_json(
    credential: ModelCredential,
    system_prompt: str,
    user_payload: dict,
    *,
    timeout: float = MODEL_TIMEOUT,
    max_tokens: int = 4096,
) -> dict[str, Any]:
    return await asyncio.wait_for(
        chat_json(credential, system_prompt, user_payload, timeout=timeout, max_tokens=max_tokens),
        timeout=timeout,
    )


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
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def build_assertions_from_raw(raw_list: Any, fallback_status: Any = None) -> list[dict]:
    built: list[dict] = []
    has_status = False
    if isinstance(raw_list, list):
        for rule in raw_list:
            if not isinstance(rule, dict):
                continue
            kind = str(rule.get('kind', '')).strip()
            op = str(rule.get('operator', 'eq')).strip()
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
                if isinstance(expected, str) and 1 <= len(expected) <= 256:
                    built.append({'kind': 'text', 'expected': expected})
            elif kind == 'json_field':
                path = normalize_field_path(str(rule.get('field', '')))
                if path and isinstance(expected, (str, int, float, bool, type(None))) and normal_scalar(expected):
                    built.append({
                        'kind': 'json_field',
                        'field': path,
                        'expected': expected,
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
        source = str(item.get('source', 'json')).strip()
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
            'secret': bool(item.get('secret')) or is_secret_key(name),
        })
    return built[:12]


def make_proposal(
    original: WorkspaceRequest, candidate: ProposedCase, evidence: InterfaceEvidence, fields: dict, secret: str,
) -> AiDraft | None:
    config = original.model_dump(mode='json')
    for change in candidate.changes:
        if not valid_field_name(change.field):
            return None
        if change.action == 'set' and not normal_scalar(change.value):
            return None
        if change.location == 'body':
            if config['method'] in {'GET', 'HEAD', 'OPTIONS'}:
                return None
            if config['body_mode'] == 'none' and change.action == 'set':
                config['body_mode'] = 'json'
                config['json_body'] = {}
            if not isinstance(config['json_body'], dict) or config['body_mode'] != 'json':
                return None
            if change.action == 'omit':
                config['json_body'].pop(change.field, None)
            else:
                config['json_body'][change.field] = change.value
        else:
            key = 'query' if change.location == 'query' else 'form_body'
            if change.location == 'form' and config['body_mode'] not in {'form', 'multipart'}:
                return None
            config[key] = [row for row in config[key] if row['name'] != change.field]
            if change.action == 'set':
                value = dumps(change.value, ensure_ascii=False) if not isinstance(change.value, str) else change.value
                config[key].append({'name': change.field, 'value': value})
    if candidate.omit_auth:
        config['auth'], config['cookies'] = {'kind': 'none'}, []
        config['headers'] = [row for row in config['headers'] if not is_secret_key(row['name'])]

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
        warnings.append('重复提交可在「接口链路」中连续编排两次请求验证幂等性。')
    try:
        return AiDraft(
            name=safe_note(candidate.name, secret)[:80] or 'AI 接口用例草稿',
            request=WorkspaceRequest.model_validate(config),
            warnings=warnings,
            purpose=safe_note(candidate.purpose, secret),
            category=candidate.category,
            analysis=evidence.model_dump(mode='json'),
            changes=candidate.changes,
            omit_auth=candidate.omit_auth,
        )
    except ValidationError:
        return None


def extract_docx_text(content_base64: str) -> str:
    try:
        raw = b64decode(content_base64, validate=True)
    except (Base64Error, ValueError):
        raise ApiError(422, 'API_AI_DOC_INVALID', 'Word 文档编码无效，请重新选择文件。') from None
    if len(raw) > 1536 * 1024:
        raise ApiError(422, 'API_AI_DOC_TOO_LARGE', 'Word 文档不能超过 1.5 MB。')
    try:
        with ZipFile(BytesIO(raw)) as archive:
            xml_bytes = archive.read('word/document.xml')
        root = ElementTree.fromstring(xml_bytes)
    except (BadZipFile, KeyError, ElementTree.ParseError):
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

    # 将文档里常见的 {id} 路径占位符转为平台变量语法 {{id}}
    path_part = PATH_PARAM_RE.sub(r'{{\1}}', path_part)
    # 去掉多余的双斜杠和非法空白
    path_part = re.sub(r'/+', '/', path_part.replace(' ', ''))
    if not path_part.startswith('/'):
        path_part = '/' + path_part
    return origin, path_part[:512], extra_query


def build_doc_draft(item: dict[str, Any], base_origin: str | None, base_prefix: str, secret: str) -> AiDraft | None:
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

    if method in {'GET', 'HEAD', 'OPTIONS'}:
        body_mode, json_body, form_body, raw_body = 'none', None, [], ''
    else:
        if body_mode == 'form' or (body_mode not in {'json', 'raw'} and form_body):
            body_mode, json_body, raw_body = 'form', None, ''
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

    config = {
        'target_id': DRAFT_TARGET,
        'origin': origin,
        'method': method,
        'path': path,
        'query': dedup_query[:24],
        'headers': headers[:24],
        'auth': auth,
        'body_mode': body_mode,
        'json_body': json_body,
        'form_body': form_body[:24],
        'raw_body': raw_body,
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
    if not fields_out and isinstance(json_body, dict):
        for fname, val in list(json_body.items())[:24]:
            if valid_field_name(fname):
                fields_out.append({'name': fname, 'location': 'body', 'kind': kind_of(val), 'required': None})

    category = str(item.get('category', 'normal')).strip()
    if category not in {'normal', 'required', 'type', 'boundary', 'auth', 'duplicate', 'business'}:
        category = 'normal'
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
            omit_auth=category == 'auth' and auth.get('kind') == 'none',
        )
    except ValidationError:
        return None


@router.post('/ai-drafts', dependencies=[SAME_ORIGIN])
def analyze_api(details: AnalyzeInput, request: Request, db: Db, session: WorkspaceChange) -> AnalysisResult:
    owner_id = session.user_id
    credential = get_model_credential(db, owner_id, details.model_config_id)
    fields, context = describe_interface(details)
    if not CAPACITY.acquire(blocking=False):
        raise ApiError(429, 'API_AI_BUSY', '模型分析正在处理其他请求，请稍后重试。')
    try:
        db.add(AuditLog(user_id=owner_id, event='api_ai_draft_requested', request_id=request.state.request_id))
        db.commit()
        raw = asyncio.run(bounded_chat_json(credential, SYSTEM_PROMPT, context, timeout=MODEL_TIMEOUT, max_tokens=3500))
        analysis = ModelAnalysis.model_validate(raw)
        drafts = [
            draft for candidate in analysis.cases
            if (draft := make_proposal(details.request, candidate, details.evidence, fields, credential.api_key)) is not None
        ]
        if not drafts:
            raise ApiError(422, 'API_AI_NO_VALID_DRAFTS', '模型未返回可审核的用例，请补充接口参数后重试。')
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
    except (ValueError, ValidationError, KeyError, IndexError, AttributeError, TypeError, RecursionError):
        raise ApiError(502, 'API_AI_RESPONSE_INVALID', '模型返回的分析草稿未通过结构校验，请调整模型或重试。') from None
    finally:
        CAPACITY.release()


@router.post('/ai-parse-doc', dependencies=[SAME_ORIGIN])
def analyze_document(details: DocAnalyzeInput, request: Request, db: Db, session: WorkspaceChange) -> AnalysisResult:
    owner_id = session.user_id
    credential = get_model_credential(db, owner_id, details.model_config_id)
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
            'goal': details.objective.strip(),
            'document': doc_text,
        }
        raw = asyncio.run(bounded_chat_json(credential, DOC_SYSTEM_PROMPT, user_payload, timeout=DOC_MODEL_TIMEOUT, max_tokens=4096))
        raw_cases = raw.get('cases')
        if not isinstance(raw_cases, list) or not raw_cases:
            raise ValueError('model returned no cases')

        drafts: list[AiDraft] = []
        for entry in raw_cases[:MAX_DOC_DRAFTS]:
            if isinstance(entry, dict):
                built = build_doc_draft(entry, base_origin, base_prefix, credential.api_key)
                if built is not None:
                    drafts.append(built)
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
    except (ValueError, ValidationError, KeyError, IndexError, AttributeError, TypeError, RecursionError):
        raise ApiError(502, 'API_AI_RESPONSE_INVALID', '模型返回的文档解析结果格式异常，请重试或换用更强的模型。') from None
    finally:
        CAPACITY.release()