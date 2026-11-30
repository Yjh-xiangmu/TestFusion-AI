from hmac import compare_digest
import os
from threading import Lock
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from .config import DEMO_ACTOR_HEADER, DEMO_RESPONSE_HEADER, DEMO_RESPONSE_MARKER, DEMO_TOKEN_HEADER, valid_demo_token

MAX_ITEMS = 256
MAX_ITEMS_PER_USER = 32

app = FastAPI(title="TestFusion 本地物料演示服务", docs_url=None, redoc_url=None, openapi_url=None)
_items: dict[int, list[str]] = {}
_items_lock = Lock()


class DemoItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


def require_demo_actor(request: Request) -> int:
    token = os.environ.get("API_TEST_DEMO_TOKEN", "")
    supplied = request.headers.getlist(DEMO_TOKEN_HEADER)
    actors = request.headers.getlist(DEMO_ACTOR_HEADER)
    if (
        not valid_demo_token(token)
        or len(supplied) != 1
        or not valid_demo_token(supplied[0])
        or not compare_digest(token, supplied[0])
        or len(actors) != 1
        or not actors[0].isascii()
        or not actors[0].isdecimal()
        or len(actors[0]) > 19
        or not 0 < int(actors[0]) <= 9_223_372_036_854_775_807
    ):
        raise HTTPException(403, "演示服务仅接受工作空间发起的请求。")
    return int(actors[0])


DemoActor = Annotated[int, Depends(require_demo_actor)]


@app.middleware("http")
async def mark_demo_response(request: Request, call_next):
    response = await call_next(request)
    response.headers[DEMO_RESPONSE_HEADER] = DEMO_RESPONSE_MARKER
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/health")
def health():
    return {"status": "ready"}


@app.get("/items/{item_id}")
def get_item(
    item_id: Annotated[int, Path(ge=1, le=9_999_999_999)],
    actor: DemoActor,
    include_details: bool = False,
    test_label: Annotated[str | None, Header(alias="X-Test-Label", max_length=256)] = None,
):
    if item_id == 1:
        name = "示例物料"
    else:
        with _items_lock:
            actor_items = _items.get(actor, [])
            index = item_id - 2
            if index >= len(actor_items):
                raise HTTPException(404, "物料不存在。")
            name = actor_items[index]
    item = {"id": item_id, "name": name}
    if include_details:
        item["details"] = {"category": "演示"}
    if test_label is not None:
        item["test_label"] = test_label
    return item


@app.post("/items", status_code=201)
def create_item(details: DemoItemInput, actor: DemoActor):
    with _items_lock:
        actor_items = _items.get(actor, [])
        if len(actor_items) >= MAX_ITEMS_PER_USER or sum(map(len, _items.values())) >= MAX_ITEMS:
            raise HTTPException(409, "演示物料数量已达上限。")
        item_id = len(actor_items) + 2
        actor_items.append(details.name)
        _items[actor] = actor_items
    return {"id": item_id, "name": details.name}
