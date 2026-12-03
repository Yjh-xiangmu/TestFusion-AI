from dataclasses import dataclass, field
from random import SystemRandom
from time import monotonic, time_ns
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import select

from .api import ApiError, Db
from .api_lab_models import ApiCollection, ApiDataset, ApiPoolVariable
from .api_lab_store import ScopedValue, Variable, owned_folder, owned_record, read_variables
from .api_sandbox import SandboxError, sandbox_call
from .api_workspace_models import ApiWorkspaceCase
from .api_workspace_schemas import DRAFT_TARGET, DatasetReadMode, JsonScalar, VariableName, WorkspaceId, is_secret_key
from .schemas import InputSchema


ScopeType = Literal['global', 'project', 'module', 'api']
ScopeKey = tuple[str, int]
CategoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=48)]
SourceType = Literal['fixed', 'random', 'ai', 'python']
DEFAULT_CATEGORY = '默认分类'
SCOPE_LABELS = {'global': '全局', 'project': '项目', 'module': '模块', 'api': '接口私有'}
RANDOM = SystemRandom()


class ScopeInput(InputSchema):
    scope_type: ScopeType = 'global'
    scope_id: WorkspaceId | None = None

    @model_validator(mode='after')
    def require_scope_id(self):
        if (self.scope_id is None) != (self.scope_type == 'global'):
            raise ValueError('scope ID must match its scope type')
        return self

    @property
    def key(self) -> ScopeKey:
        return self.scope_type, self.scope_id or 0


class RandomRule(InputSchema):
    kind: Literal['mobile_cn', 'mobile_tw', 'name_zh', 'email', 'integer', 'uuid', 'timestamp']
    minimum: int = Field(default=0, strict=True, ge=-1_000_000_000, le=1_000_000_000)
    maximum: int = Field(default=999_999, strict=True, ge=-1_000_000_000, le=1_000_000_000)

    @model_validator(mode='after')
    def order_range(self):
        if self.minimum > self.maximum:
            raise ValueError('minimum must not exceed maximum')
        return self


class PoolDefinitionInput(InputSchema):
    name: VariableName
    source_type: SourceType = 'fixed'
    value: JsonScalar = Field(default=None, repr=False)
    rule: RandomRule | None = None
    script: str = Field(default='', max_length=4096, repr=False)
    secret: bool = False
    description: str = Field(default='', max_length=200)

    @model_validator(mode='after')
    def check_source(self):
        if self.source_type == 'fixed':
            valid = self.rule is None and not self.script
        elif self.source_type == 'random':
            valid = self.rule is not None and not self.script
        elif self.source_type == 'python':
            valid = bool(self.script.strip()) and self.rule is None
        else:
            valid = (self.rule is not None) != bool(self.script.strip())
        if not valid:
            raise ValueError('the selected source requires a matching rule or script')
        return self


class PoolVariableInput(ScopeInput, PoolDefinitionInput):
    category: CategoryName = DEFAULT_CATEGORY


@dataclass(frozen=True)
class WorkbenchLocation:
    project_id: int | None = None
    module_id: int | None = None
    case_id: int | None = None

    def keys(self) -> tuple[ScopeKey, ...]:
        return tuple((name, value) for name, value in (
            ('global', 0), ('project', self.project_id), ('module', self.module_id), ('api', self.case_id),
        ) if value is not None)


def owned_location(db: Db, owner_id: int, project_id: int | None, module_id: int | None) -> WorkbenchLocation:
    if module_id is not None:
        folder = owned_folder(db, owner_id, module_id)
        if project_id is not None and project_id != folder.collection_id:
            raise ApiError(422, 'API_TEST_FOLDER_COLLECTION_MISMATCH', '该模块不属于所选项目。')
        return WorkbenchLocation(folder.collection_id, folder.id)
    if project_id is not None:
        owned_record(db, ApiCollection, owner_id, project_id)
    return WorkbenchLocation(project_id)


def scope_location(db: Db, owner_id: int, scope: ScopeInput) -> WorkbenchLocation:
    if scope.scope_type == 'global':
        return WorkbenchLocation()
    if scope.scope_type in {'project', 'module'}:
        return owned_location(db, owner_id, scope.scope_id if scope.scope_type == 'project' else None,
                              scope.scope_id if scope.scope_type == 'module' else None)
    case = owned_record(db, ApiWorkspaceCase, owner_id, scope.scope_id)
    return WorkbenchLocation(case.collection_id, case.folder_id, case.id)


def random_value(rule: RandomRule) -> JsonScalar:
    if rule.kind == 'mobile_cn':
        return f'1{RANDOM.choice("356789")}{RANDOM.randrange(10**9):09d}'
    if rule.kind == 'mobile_tw':
        return f'09{RANDOM.randrange(10**8):08d}'
    if rule.kind == 'name_zh':
        return RANDOM.choice('陈林黄张李王吴赵刘郑') + RANDOM.choice(('小安', '佳宁', '雨晴', '一诺', '明远', '子衡', '若溪'))
    if rule.kind == 'email':
        return f'test-{uuid4().hex[:12]}@example.test'
    if rule.kind == 'integer':
        return RANDOM.randint(rule.minimum, rule.maximum)
    if rule.kind == 'uuid':
        return str(uuid4())
    return time_ns() // 1_000_000


def dataset_accessible(dataset: ApiDataset, location: WorkbenchLocation) -> bool:
    return (dataset.scope_type, dataset.scope_id) in location.keys()


def dataset_usable(dataset: ApiDataset, locations: list[WorkbenchLocation]) -> None:
    if not locations or not all(dataset_accessible(dataset, location) for location in locations):
        raise ApiError(422, 'API_TEST_DATASET_SCOPE', '此 CSV 数据集超出当前请求或流程的作用域。')


def iteration_rows(
    dataset: ApiDataset | None, repeat: int, mode: DatasetReadMode | None,
) -> list[dict[str, JsonScalar]]:
    if dataset is None:
        return [{} for _ in range(repeat)]
    rows = dataset.rows
    if not rows:
        raise ApiError(422, 'API_TEST_DATASET_EMPTY', 'CSV 数据集没有数据行。')
    selection = mode or dataset.read_mode
    if selection == 'sequential':
        return rows
    if selection == 'stop':
        return rows[:repeat]
    if selection == 'cycle':
        return [rows[index % len(rows)] for index in range(repeat)]
    return [RANDOM.choice(rows) for _ in range(repeat)]


@dataclass(frozen=True)
class PoolDefinition:
    name: str
    scope_type: str
    source_type: str
    stored: bytes | None = field(repr=False)
    config: dict = field(repr=False)
    secret: bool

    @property
    def source(self) -> str:
        return SCOPE_LABELS[self.scope_type] + '变量池'

    def fixed_value(self, owner_id: int) -> Variable:
        items = read_variables(self.stored, owner_id)
        if len(items) != 1 or items[0].name != self.name:
            raise ApiError(503, 'API_TEST_VARIABLES_UNREADABLE', '变量池中的固定值无法读取。')
        return items[0]


def definition_for(row: ApiPoolVariable) -> PoolDefinition:
    return PoolDefinition(row.name, row.scope_type, row.source_type, row.value, row.rule_config or {}, row.secret)


def pool_snapshot(db: Db, owner_id: int, locations: list[WorkbenchLocation]) -> dict[ScopeKey, list[PoolDefinition]]:
    keys = {key for location in locations for key in location.keys()}
    definitions: dict[ScopeKey, list[PoolDefinition]] = {}
    if keys:
        for row in db.scalars(select(ApiPoolVariable).where(ApiPoolVariable.owner_id == owner_id).order_by(ApiPoolVariable.id)):
            key = (row.scope_type, row.scope_id)
            if key in keys:
                definitions.setdefault(key, []).append(definition_for(row))
    return definitions


def pool_layers(snapshot: dict[ScopeKey, list[PoolDefinition]], location: WorkbenchLocation) -> dict[str, PoolDefinition]:
    return {item.name: item for key in location.keys() for item in snapshot.get(key, ())}


def variable_allowed(item: ScopedValue, target_id: str, *, manual: bool = False) -> bool:
    if not item.secret:
        return True
    if manual:
        return item.target_id in (None, target_id)
    if target_id == DRAFT_TARGET:
        return item.source in {'临时输入', '前置脚本', '临时提取'} and item.target_id in (None, target_id)
    return item.target_id in (None, target_id)


def script_inputs(values: dict[str, ScopedValue], target_id: str, *, manual: bool = False) -> tuple[dict, bool]:
    supported = {key: item for key, item in values.items() if variable_allowed(item, target_id, manual=manual)}
    return {key: item.value for key, item in supported.items()}, any(item.secret for item in supported.values())


def resolve_pool(
    owner_id: int, snapshot: dict[ScopeKey, list[PoolDefinition]], location: WorkbenchLocation,
    base: dict[str, ScopedValue], upstream: dict[str, ScopedValue], overrides: dict[str, ScopedValue],
    target_id: str, deadline: float, *, manual: bool = False, preflight: bool = False,
) -> tuple[dict[str, ScopedValue], set[str]]:
    high = {**upstream, **overrides}
    values = dict(base)
    dynamic: set[str] = set()
    scripts = []
    for name, definition in pool_layers(snapshot, location).items():
        if name in high:
            continue
        config = definition.config
        if definition.source_type == 'fixed':
            value = definition.fixed_value(owner_id).value
        elif preflight:
            value = 'pending'
            dynamic.add(name)
        elif 'rule' in config:
            value = random_value(RandomRule.model_validate(config['rule']))
        else:
            scripts.append(definition)
            continue
        values[name] = ScopedValue(value, definition.secret, definition.source, target_id)
    values.update(high)
    for definition in scripts:
        inputs, uses_secrets = script_inputs(values, target_id, manual=manual)
        output = sandbox_call('script', script=definition.config['script'], values=inputs,
                              timeout=deadline - monotonic())
        if output.get('result') is None:
            raise SandboxError(f'变量 {definition.name} 的脚本没有产生结果。')
        values[definition.name] = ScopedValue(
            output['result'], definition.secret or uses_secrets, definition.source, target_id,
        )
    return values, dynamic