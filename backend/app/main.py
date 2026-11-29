import logging
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from .api import ApiError, router
from .config import DatabaseConfigurationError


app = FastAPI(title="TestFusion AI", version="0.1.0", docs_url=None, redoc_url=None)
app.include_router(router)
logger = logging.getLogger("testfusion.api")


@app.middleware("http")
async def response_metadata(request: Request, call_next):
    request.state.request_id = uuid4().hex
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(ApiError)
def api_error(request: Request, error: ApiError) -> JSONResponse:
    return JSONResponse(
        {"code": error.code, "message": error.message, "request_id": request.state.request_id},
        status_code=error.status, headers=error.headers,
    )


@app.exception_handler(RequestValidationError)
def validation_error(request: Request, _: RequestValidationError) -> JSONResponse:
    return api_error(request, ApiError(422, "VALIDATION_ERROR", "提交的内容格式有误，请检查必填项和输入长度。"))


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(DatabaseConfigurationError)
def database_error(request: Request, error: Exception) -> JSONResponse:
    logger.warning("Database unavailable request_id=%s type=%s", request.state.request_id, type(error).__name__)
    return api_error(request, ApiError(503, "DATABASE_NOT_READY", "数据库暂时不可用，请稍后重试。"))


@app.exception_handler(HTTPException)
def http_error(request: Request, error: HTTPException) -> JSONResponse:
    return api_error(request, ApiError(error.status_code, "HTTP_ERROR", "请求的资源或方法不可用。", error.headers))
