from json import dumps, loads
import re
from time import perf_counter
from typing import Annotated, Literal

import httpx
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, JsonValue, field_validator, model_validator

from .config import DEMO_ACTOR_HEADER, DEMO_RESPONSE_HEADER, DEMO_RESPONSE_MARKER, DEMO_TOKEN_HEADER
from .schemas import InputSchema


DEMO_URL = "http://127.0.0.1:8001"
DEMO_TARGET_ID = "local-demo"
DEMO_TARGET_NAME = "本地物料演示服务"
MAX_RESPONSE_BYTES = 16 * 1024
MAX_JSON_BYTES = 4 * 1024
MAX_RUN_REQUEST_BYTES = 64 * 1024
TIMEOUT_SECONDS = 3.0
ALLOWED_HEADERS = {"accept", "content-type", "x-test-label"}
ITEM_PATH = re.compile(r"/items/[1-9][0-9]{0,9}", flags=re.ASCII)
FIELD_PATTERN = r"^(?:[A-Za-z_][A-Za-z0-9_-]*|[0-9]+)(?:\.(?:[A-Za-z_][A-Za-z0-9_-]*|[0-9]+))*$"
MISSING = object()


class DemoRunRoute(APIRoute):
    max_request_bytes = MAX_RUN_REQUEST_BYTES

    def get_route_handler(self):
        original = super().get_route_handler()

        async def run_with_bounded_body(request: Request):
            received = 0

            async def bounded_receive():
                nonlocal received
                message = await request.receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > self.max_request_bytes:
                        raise HTTPException(413)
                return message

            return await original(Request(request.scope, receive=bounded_receive))

        return run_with_bounded_body


def validate_json_size(value: JsonValue) -> None:
    encoded = dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError("JSON exceeds the local demo limit")


class QueryInput(InputSchema):
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
    value: str = Field(max_length=256)
    enabled: bool = Field(default=True, strict=True)

    @field_validator("value")
    @classmethod
    def require_utf8(cls, value: str) -> str:
        value.encode("utf-8")
        return value


class HeaderInput(InputSchema):
    name: str = Field(max_length=32)
    value: str = Field(min_length=1, max_length=256, pattern=r"^[!-~](?:[ -~]*[!-~])?$")

    @model_validator(mode="after")
    def require_allowed_header(self):
        name = self.name.lower()
        if name not in ALLOWED_HEADERS:
            raise ValueError("header is not allowed in the local demo")
        if name == "content-type" and self.value.lower() != "application/json":
            raise ValueError("only application/json content type is allowed")
        return self


class StatusAssertion(InputSchema):
    kind: Literal["status"]
    expected: int = Field(strict=True, ge=100, le=599)
    operator: Literal["eq", "ne"] = "eq"


class JsonFieldAssertion(InputSchema):
    kind: Literal["json_field"]
    field: str = Field(pattern=FIELD_PATTERN, max_length=128)
    expected: JsonValue
    operator: Literal["eq", "ne", "lte", "contains"] = "eq"

    @field_validator("expected")
    @classmethod
    def bound_expected(cls, value: JsonValue) -> JsonValue:
        validate_json_size(value)
        return value


class DurationAssertion(InputSchema):
    kind: Literal["duration"]
    expected: int = Field(strict=True, ge=1, le=60_000)


class TextAssertion(InputSchema):
    kind: Literal["text"]
    expected: str = Field(min_length=1, max_length=256)


AssertionInput = Annotated[StatusAssertion | JsonFieldAssertion | DurationAssertion | TextAssertion, Field(discriminator="kind")]


class TestRunInput(InputSchema):
    target_id: Literal[DEMO_TARGET_ID]
    method: Literal["GET", "POST"]
    path: str = Field(max_length=40)
    query: list[QueryInput] = Field(default_factory=list, max_length=8)
    headers: list[HeaderInput] = Field(default_factory=list, max_length=8)
    json_body: dict[str, JsonValue] | None = None
    assertions: list[AssertionInput] = Field(
        default_factory=list, max_length=8,
    )

    @model_validator(mode="after")
    def check_demo_request(self):
        if self.method == "GET":
            if ITEM_PATH.fullmatch(self.path) is None or self.json_body is not None:
                raise ValueError("GET requires an allowed item path and no request body")
        elif self.path != "/items":
            raise ValueError("POST is limited to the items collection")
        if len({header.name.lower() for header in self.headers}) != len(self.headers):
            raise ValueError("duplicate headers are not allowed")
        if self.json_body is not None:
            validate_json_size(self.json_body)
        return self


class AssertionResult(BaseModel):
    kind: Literal["status", "json_field", "duration", "text"]
    field: str | None = None
    expected: JsonValue
    actual: JsonValue = None
    passed: bool
    message: str


class EvidencePair(BaseModel):
    name: str
    value: str


class RequestEvidence(BaseModel):
    method: str
    url: str
    headers: list[EvidencePair] = Field(default_factory=list)
    body: str = ""


class VariableUse(BaseModel):
    name: str
    source: str
    secret: bool
    value: JsonValue = None


class TestRunResult(BaseModel):
    status: Literal["completed", "passed", "failed", "error"]
    status_code: int | None = None
    duration_ms: int
    content_type: str | None = None
    body: str = ""
    body_truncated: bool = False
    error: str | None = None
    assertions: list[AssertionResult] = Field(default_factory=list)
    response_headers: list[EvidencePair] = Field(default_factory=list)
    response_bytes: int | None = None
    actual_request: RequestEvidence | None = None
    extracted: dict[str, JsonValue] = Field(default_factory=dict)
    variables_used: list[VariableUse] = Field(default_factory=list)
    skipped: bool = False
    wait_ms: int = 0


def get_json_field(document: JsonValue, field: str):
    value = document
    for part in field.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            return MISSING
    return value


def same_json_value(actual: JsonValue, expected: JsonValue) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(same_json_value(a, e) for a, e in zip(actual, expected))
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(same_json_value(actual[key], expected[key]) for key in actual)
    return actual == expected


def reject_nonfinite(_: str) -> None:
    raise ValueError("non-finite values are not valid JSON")


def compare_assertion(actual: JsonValue, expected: JsonValue, operator: str) -> bool:
    if operator == "ne":
        return not same_json_value(actual, expected)
    if operator == "lte":
        return type(actual) in (int, float) and type(expected) in (int, float) and actual <= expected
    if operator == "contains":
        return isinstance(actual, str) and isinstance(expected, str) and expected in actual
    return same_json_value(actual, expected)


def evaluate_assertions(
    assertions: list[AssertionInput], status_code: int,
    content_type: str | None, body: str, truncated: bool, duration: int = 0,
) -> list[AssertionResult]:
    document = MISSING
    media_type = (content_type or "").partition(";")[0].strip().lower()
    if not truncated and (media_type == "application/json" or media_type.endswith("+json")):
        try:
            document = loads(body, parse_constant=reject_nonfinite)
        except (ValueError, RecursionError):
            pass

    results = []
    for assertion in assertions:
        field = assertion.field if isinstance(assertion, JsonFieldAssertion) else None
        if isinstance(assertion, StatusAssertion):
            actual = status_code
            passed = compare_assertion(actual, assertion.expected, assertion.operator)
            message = "状态码符合预期。" if passed else "状态码未满足断言。"
        elif isinstance(assertion, DurationAssertion):
            actual, passed = duration, duration <= assertion.expected
            message = "耗时符合预期。" if passed else "响应耗时超过上限。"
        elif isinstance(assertion, TextAssertion):
            passed = assertion.expected in body
            actual = "已找到" if passed else "未找到"
            message = "响应包含指定文本。" if passed else ("已读取的响应未找到指定文本。" if truncated else "响应未包含指定文本。")
        elif document is MISSING:
            actual, passed = None, False
            message = "响应未包含可校验的完整 JSON。"
        else:
            value = get_json_field(document, field)
            actual = None if value is MISSING else value
            passed = value is not MISSING and compare_assertion(actual, assertion.expected, assertion.operator)
            if value is MISSING:
                message = "JSON 字段不存在。"
            else:
                message = "JSON 字段匹配。" if passed else "JSON 字段与预期不同。"
        results.append(AssertionResult(
            kind=assertion.kind, field=field, expected=assertion.expected,
            actual=actual, passed=passed, message=message,
        ))
    return results


class DemoProtocolError(Exception):
    pass


def run_demo_request(details: TestRunInput, actor_id: int, token: str) -> TestRunResult:
    started = perf_counter()

    def duration_ms() -> int:
        return round((perf_counter() - started) * 1000)

    arguments = {"json": details.json_body} if details.json_body is not None else {}
    headers = {header.name: header.value for header in details.headers}
    headers["Accept-Encoding"] = "identity"
    headers[DEMO_ACTOR_HEADER] = str(actor_id)
    headers[DEMO_TOKEN_HEADER] = token

    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=TIMEOUT_SECONDS) as client:
            with client.stream(
                details.method, f"{DEMO_URL}{details.path}", headers=headers,
                params=[(value.name, value.value) for value in details.query if value.enabled], **arguments,
            ) as response:
                if response.headers.get(DEMO_RESPONSE_HEADER) != DEMO_RESPONSE_MARKER:
                    raise DemoProtocolError
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise DemoProtocolError
                status_code = response.status_code
                content_type = response.headers.get("Content-Type")
                raw_body = bytearray()
                for chunk in response.iter_raw():
                    if perf_counter() - started > TIMEOUT_SECONDS:
                        raise httpx.TimeoutException("Local demo deadline elapsed")
                    remaining = MAX_RESPONSE_BYTES + 1 - len(raw_body)
                    raw_body.extend(chunk[:remaining])
                    if len(raw_body) > MAX_RESPONSE_BYTES:
                        break
    except httpx.TimeoutException:
        return TestRunResult(status="error", duration_ms=duration_ms(), error="本地演示服务响应超时。")
    except (httpx.RequestError, DemoProtocolError):
        return TestRunResult(status="error", duration_ms=duration_ms(), error="本地演示服务暂不可用。")

    truncated = len(raw_body) > MAX_RESPONSE_BYTES
    body = bytes(raw_body[:MAX_RESPONSE_BYTES]).decode("utf-8", errors="replace")
    duration = duration_ms()
    assertions = evaluate_assertions(details.assertions, status_code, content_type, body, truncated, duration)
    status = "completed"
    if assertions:
        status = "passed" if all(assertion.passed for assertion in assertions) else "failed"
    return TestRunResult(
        status=status, status_code=status_code, duration_ms=duration, content_type=content_type,
        body=body, body_truncated=truncated, assertions=assertions,
    )
