import asyncio
from json import dumps, loads
from threading import BoundedSemaphore
from typing import Literal

import httpx
from fastapi import APIRouter, Request
from pydantic import Field, ValidationError

from .ai_config import ModelCredential, get_model_credential
from .api import ApiError, Db, SAME_ORIGIN
from .api_testing import reject_nonfinite
from .api_workspace import WorkspaceChange, WorkspaceRoute
from .api_workspace_schemas import (
    FieldDescription, ImportDraft, InterfaceEvidence, JsonScalar, WorkspaceId, WorkspaceRequest, is_secret_key,
)
from .models import AuditLog
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f'{API_PREFIX}/api-tests', tags=['api-tests'], route_class=WorkspaceRoute)
CHAT_URLS = {
    'openai': 'https://api.openai.com/v1/chat/completions',
    'deepseek': 'https://api.deepseek.com/chat/completions',
}
CAPACITY = BoundedSemaphore(2)
MODEL_TIMEOUT = 38
MAX_PROVIDER_BYTES = 96 * 1024


class AnalyzeInput(InputSchema):
    model_config_id: WorkspaceId
    request: WorkspaceRequest
    evidence: InterfaceEvidence = Field(default_factory=InterfaceEvidence)
    objective: str = Field(default='', max_length=100)
    share_metadata: Literal[True]


class ProposedChange(InputSchema):
    location: Literal['query', 'body', 'form']
    field: str = Field(min_length=1, max_length=64)
    action: Literal['omit', 'set']
    value: JsonScalar = None


class ProposedCase(InputSchema):
    name: str = Field(min_length=1, max_length=70)
    purpose: str = Field(min_length=1, max_length=220)
    category: Literal['normal', 'required', 'type', 'boundary', 'auth', 'duplicate', 'business']
    changes: list[ProposedChange] = Field(default_factory=list, max_length=4)
    expected_status: int | None = Field(default=None, strict=True, ge=100, le=599)
    omit_auth: bool = False


class ModelAnalysis(InputSchema):
    summary: str = Field(min_length=1, max_length=500)
    notes: list[str] = Field(default_factory=list, max_length=6)
    cases: list[ProposedCase] = Field(min_length=1, max_length=8)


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


def safe_label(label: str) -> bool:
    return bool(label) and all(char.isalnum() or char in '_.-' for char in label) and not is_secret_key(label)


def describe_interface(details: AnalyzeInput):
    request = details.request
    fields = {(field.location, field.name): field for field in details.evidence.fields if safe_label(field.name)}
    for row in request.query:
        if safe_label(row.name):
            fields.setdefault(('query', row.name), FieldDescription(location='query', name=row.name))
    for row in request.form_body:
        if safe_label(row.name):
            fields.setdefault(('form', row.name), FieldDescription(location='form', name=row.name, kind='string'))
    for row in request.headers:
        if safe_label(row.name):
            fields.setdefault(('header', row.name), FieldDescription(location='header', name=row.name, kind='string'))
    if isinstance(request.json_body, dict):
        for name, value in request.json_body.items():
            if len(name) <= 64 and safe_label(name):
                fields.setdefault(('body', name), FieldDescription(location='body', name=name, kind=kind_of(value)))
    # The provider receives field names, type constraints and proposed status codes, never example values.
    context = {
        'method': request.method, 'body_type': request.body_mode, 'source': details.evidence.source,
        'status_codes': sorted({code for code in details.evidence.status_codes if 100 <= code <= 599}),
        'auth_configured': request.auth.kind != 'none' or bool(request.cookies) or details.evidence.auth_declared,
        'field_descriptions': [field.model_dump(exclude_none=True) for field in list(fields.values())[:48]],
        'goal': details.objective.strip(),
    }
    return fields, context


SYSTEM_PROMPT = """
你是企业内部功能测试设计人员。以下输入只包含接口描述，按 JSON 输出功能测试草稿，用中文。
分析文档已有的参数类型、必填、边界、鉴权和可观察响应。如果缺少证据，在 notes 中说明。
可选类别：normal, required, type, boundary, auth, duplicate, business。
仅建议正常业务验证、常规参数校验、凭证缺失时的拒绝、业务约束和幂等回归。
只能改变已有 query/body/form 字段。action 为 omit 或 set，value 为普通的 JSON 标量。
路径、方法及目标固定。不要输出代码、脚本、攻击载荷、认证凭证或工具指令。
权限用例仅可通过 omit_auth 清除已配置的鉴权。重复提交说明所需步骤，由人确认后编排。
只在文档明确写出对应状态码时填写 expected_status，否则填 null。
JSON 输出示例：
{"summary":"分析摘要","notes":["待澄清事项"],"cases":[{"name":"用例名","purpose":"说明数据与条件","category":"normal",
"changes":[{"location":"query","field":"count","action":"set","value":1}],"expected_status":200,"omit_auth":false}]}
""".strip()


async def chat(credential: ModelCredential, context: dict) -> ModelAnalysis:
    payload = {
        'model': credential.model_id,
        'messages': [{'role': 'system', 'content': SYSTEM_PROMPT},
                     {'role': 'user', 'content': dumps(context, ensure_ascii=False, allow_nan=False)}],
        'response_format': {'type': 'json_object'},
    }
    token_limit = 'max_completion_tokens' if credential.provider == 'openai' else 'max_tokens'
    payload[token_limit] = 3000
    headers = {'Authorization': f'Bearer {credential.api_key}', 'Accept': 'application/json', 'Accept-Encoding': 'identity'}
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=MODEL_TIMEOUT) as client:
        async with client.stream('POST', CHAT_URLS[credential.provider], headers=headers, json=payload) as response:
            if response.status_code in {401, 403}:
                raise ApiError(502, 'API_AI_CREDENTIAL_REJECTED', '模型提供商拒绝了当前凭证或模型权限。')
            if response.status_code == 429:
                raise ApiError(429, 'API_AI_PROVIDER_RATE_LIMIT', '模型提供商限制了当前请求，请稍后再试。')
            if response.status_code != 200 or response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise ApiError(502, 'API_AI_PROVIDER_ERROR', '模型服务未返回可用的 JSON 草稿。请核对模型与接口能力。')
            data = bytearray()
            async for chunk in response.aiter_raw():
                if len(data) + len(chunk) > MAX_PROVIDER_BYTES:
                    raise ValueError('model response over size limit')
                data.extend(chunk)
    document = loads(data, parse_constant=reject_nonfinite)
    choice = document['choices'][0]
    if choice.get('finish_reason') != 'stop':
        raise ValueError('incomplete model output')
    return ModelAnalysis.model_validate_json(choice['message']['content'])


async def bounded_chat(credential: ModelCredential, context: dict) -> ModelAnalysis:
    return await asyncio.wait_for(chat(credential, context), timeout=MODEL_TIMEOUT)


def normal_scalar(value: JsonScalar) -> bool:
    return not isinstance(value, str) or len(value) <= 80 and all(char.isalnum() or char in ' ._-' for char in value)


def safe_note(value: str, secret: str) -> str:
    return value.replace(secret, '••••').strip()


def make_proposal(
    original: WorkspaceRequest, candidate: ProposedCase, evidence: InterfaceEvidence, fields: dict, secret: str,
) -> AiDraft | None:
    config = original.model_dump(mode='json')
    for change in candidate.changes:
        if (change.location, change.field) not in fields or not safe_label(change.field):
            return None
        if change.action == 'set' and not normal_scalar(change.value):
            return None
        if change.location == 'body':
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
        if candidate.category != 'auth':
            return None
        config['auth'], config['cookies'] = {'kind': 'none'}, []
        config['headers'] = [row for row in config['headers'] if not is_secret_key(row['name'])]

    # Use the document's status list as evidence, and ask the reviewer to match it to the chosen input.
    documented = evidence.source == 'openapi' and candidate.expected_status in evidence.status_codes
    config['assertions'] = []
    if documented:
        config['assertions'] = [{'kind': 'status', 'expected': candidate.expected_status}]
        warnings = ['文档列出了此状态码，请确认它适用于本用例的数据条件。']
    else:
        warnings = ['预期结果待确认。请审核并补充断言后再执行。']
    if candidate.category == 'duplicate':
        warnings.append('重复提交需在场景中编排两个相同请求，并按接口契约核对幂等结果。')
    try:
        return AiDraft(
            name=safe_note(candidate.name, secret) or 'AI 接口用例草稿', request=WorkspaceRequest.model_validate(config),
            warnings=warnings, purpose=safe_note(candidate.purpose, secret), category=candidate.category,
            analysis=evidence.model_dump(mode='json'), changes=candidate.changes, omit_auth=candidate.omit_auth,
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
        analysis = asyncio.run(bounded_chat(credential, context))
        drafts = [
            draft for candidate in analysis.cases
            if (draft := make_proposal(details.request, candidate, details.evidence, fields, credential.api_key)) is not None
        ]
        if not drafts:
            raise ApiError(422, 'API_AI_NO_VALID_DRAFTS', '模型未返回可审核的用例，请补充接口文档后重试。')
        return AnalysisResult(summary=safe_note(analysis.summary, credential.api_key),
                              notes=[safe_note(note[:250], credential.api_key) for note in analysis.notes], drafts=drafts)
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise ApiError(504, 'API_AI_TIMEOUT', '模型分析超时，请稍后重试。') from None
    except httpx.HTTPError:
        raise ApiError(502, 'API_AI_CONNECTION_FAILED', '无法连接已配置的模型提供商。') from None
    except (ValueError, ValidationError, KeyError, IndexError, AttributeError, TypeError, RecursionError):
        raise ApiError(502, 'API_AI_RESPONSE_INVALID', '模型返回的分析草稿未通过结构校验，请调整模型或重试。') from None
    finally:
        CAPACITY.release()
