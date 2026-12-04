"""Connection-scoped SQL knowledge and schema selection for model prompts."""

from collections import defaultdict, deque
from dataclasses import dataclass
from hashlib import sha256
from json import dumps
import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError, model_validator

from .api import ApiError, Db
from .api_lab_models import ApiProjectDatabase, ApiProjectDatabaseKnowledge
from .db import utc_now
from .schemas import InputSchema


Identifier = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
Explanation = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Alias = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Cardinality = Literal["unknown", "one_to_one", "one_to_many", "many_to_one", "many_to_many"]
MAX_KNOWLEDGE_BYTES = 512 * 1024
MAX_CONTEXT_CHARS = 30_000
MAX_IMPORT_DETAILED_TABLES = 20
LARGE_SQL_TABLE_COUNT = 40
MAX_SQL_DETAILED_TABLES = 25
WORD = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")


class FieldNote(InputSchema):
    name: Identifier
    description: Explanation = ""
    unit: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] = ""
    values: Explanation = ""


class TableNote(InputSchema):
    name: Identifier
    description: Explanation = ""
    aliases: list[Alias] = Field(default_factory=list, max_length=12)
    fields: list[FieldNote] = Field(default_factory=list, max_length=1024)

    @model_validator(mode="after")
    def unique_fields(self):
        if len({field.name for field in self.fields}) != len(self.fields):
            raise ValueError("同一张表的字段说明不能重复。")
        return self


class JoinPair(InputSchema):
    from_column: Identifier
    to_column: Identifier


class KnowledgeRelation(InputSchema):
    from_table: Identifier
    to_table: Identifier
    columns: list[JoinPair] = Field(min_length=1, max_length=32)
    cardinality: Cardinality = "unknown"
    description: Explanation = ""

    @model_validator(mode="after")
    def unique_mapping(self):
        if (
            len({pair.from_column for pair in self.columns}) != len(self.columns)
            or len({pair.to_column for pair in self.columns}) != len(self.columns)
        ):
            raise ValueError("关系中的字段映射不能重复。")
        return self


def relation_identity(relation: dict) -> tuple:
    left, right = relation["from_table"], relation["to_table"]
    return tuple(sorted(
        tuple(sorted(((left, pair["from_column"]), (right, pair["to_column"]))))
        for pair in relation["columns"]
    ))


class KnowledgeContent(InputSchema):
    table_notes: list[TableNote] = Field(default_factory=list, max_length=1000)
    relations: list[KnowledgeRelation] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def unique_entries(self):
        if len({table.name for table in self.table_notes}) != len(self.table_notes):
            raise ValueError("同一张表的说明不能重复。")
        if len({relation_identity(relation.model_dump()) for relation in self.relations}) != len(self.relations):
            raise ValueError("相同的表关系只能保留一条。")
        return self


class KnowledgeDocument(KnowledgeContent):
    scope_key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    revision: Annotated[int, Field(strict=True, ge=0, le=2**31 - 2)]


class PromptRelation(KnowledgeRelation):
    source: Literal["foreign_key", "manual"]
    name: str = ""


class SqlDraftContext(InputSchema):
    tables: list[str]
    relations: list[PromptRelation]
    limited: bool
    total_tables: int


def _scope_key(row: ApiProjectDatabase) -> str:
    return sha256(f"{row.host}\n{row.port}\n{row.database_name}".encode()).hexdigest()


def check_knowledge_scope(row: ApiProjectDatabase, scope_key: str) -> None:
    if scope_key != _scope_key(row):
        raise ApiError(409, "PROJECT_DB_KNOWLEDGE_CHANGED", "数据库连接已更新，请重新打开知识库后导入。")


def read_knowledge(db: Db, row: ApiProjectDatabase) -> KnowledgeDocument:
    scope_key = _scope_key(row)
    saved = db.get(ApiProjectDatabaseKnowledge, (row.id, scope_key))
    if saved is None:
        return KnowledgeDocument(scope_key=scope_key, revision=0)
    try:
        return KnowledgeDocument(scope_key=scope_key, revision=saved.revision, **saved.content)
    except (TypeError, ValidationError):
        raise ApiError(503, "PROJECT_DB_KNOWLEDGE_UNREADABLE", "已保存的数据库知识库暂不可读取。") from None


def write_knowledge(db: Db, row: ApiProjectDatabase, update: KnowledgeDocument) -> KnowledgeDocument:
    scope_key = _scope_key(row)
    saved = db.get(ApiProjectDatabaseKnowledge, (row.id, scope_key))
    revision = saved.revision if saved is not None else 0
    if update.scope_key != scope_key or update.revision != revision:
        raise ApiError(409, "PROJECT_DB_KNOWLEDGE_CHANGED", "连接或知识库已更新，请重新打开知识库后编辑。")
    if len(update.model_dump_json().encode()) > MAX_KNOWLEDGE_BYTES:
        raise ApiError(422, "PROJECT_DB_KNOWLEDGE_TOO_LARGE", "知识库内容过大，请缩短表和字段说明。")
    content = update.model_dump(exclude={"scope_key", "revision"})
    if saved is None:
        db.add(ApiProjectDatabaseKnowledge(database_id=row.id, scope_key=scope_key, revision=1, content=content))
    else:
        saved.revision += 1
        saved.content = content
        saved.updated_at = utc_now()
    return update.model_copy(update={"revision": revision + 1})


@dataclass(frozen=True)
class PromptSchema:
    tables: list[dict]
    relations: list[dict]
    limited: bool
    total_tables: int

    def reference(self) -> SqlDraftContext:
        return SqlDraftContext(
            tables=[table["name"] for table in self.tables],
            relations=self.relations,
            limited=self.limited,
            total_tables=self.total_tables,
        )


def _terms(text: str) -> set[str]:
    terms = set()
    for word in WORD.findall(text.casefold()):
        if word.isascii():
            if len(word) >= 3:
                terms.add(word)
        else:
            for width in (2, 3):
                terms.update(word[index:index + width] for index in range(len(word) - width + 1))
    return terms


def _mentions(text: str, label: str) -> bool:
    label = label.casefold().strip()
    if len(label) < 2:
        return False
    if label.isascii():
        return re.search(r"(?<![a-z0-9_])" + re.escape(label) + r"(?![a-z0-9_])", text) is not None
    return label in text


def _score_columns(columns: list[dict], query: str, terms: set[str]) -> dict[str, int]:
    return {
        column["name"]: (25 if _mentions(query, column["name"]) else 0)
        + min(24, 4 * len(terms & _terms(" ".join(
            str(column.get(key, "")) for key in ("name", "description", "unit", "values")
        ))))
        for column in columns
    }


def _enrich_tables(catalog: dict, knowledge: KnowledgeContent) -> dict[str, dict]:
    notes = {table.name: table for table in knowledge.table_notes}
    tables = {}
    for table in catalog["tables"]:
        name = table["name"]
        note = notes.get(name)
        fields = {field.name: field for field in note.fields} if note else {}
        columns = []
        for raw in table["columns"]:
            column = {key: value for key, value in raw.items() if key != "comment"}
            explanation = fields.get(column["name"])
            description = (explanation.description if explanation else "") or raw.get("comment")
            if description:
                column["description"] = description
            if explanation and explanation.unit:
                column["unit"] = explanation.unit
            if explanation and explanation.values:
                column["values"] = explanation.values
            columns.append(column)
        entry = {"name": name, "columns": columns}
        description = (note.description if note else "") or table.get("comment")
        if description:
            entry["description"] = description
        if note and note.aliases:
            entry["aliases"] = note.aliases
        tables[name] = entry
    return tables


def _valid_relations(catalog: dict, knowledge: KnowledgeContent, tables: dict[str, dict]) -> list[dict]:
    columns = {name: {column["name"] for column in table["columns"]} for name, table in tables.items()}
    by_join = {relation_identity(relation): relation for relation in catalog["foreign_keys"]}
    for relation in knowledge.relations:
        if all(
            pair.from_column in columns.get(relation.from_table, ())
            and pair.to_column in columns.get(relation.to_table, ())
            for pair in relation.columns
        ):
            document = relation.model_dump() | {"source": "manual"}
            by_join[relation_identity(document)] = document
    return list(by_join.values())


def _table_order(
    ranked: list[str], matches: list[str], anchors: list[str], relations: list[dict],
) -> tuple[list[str], set[frozenset[str]]]:
    neighbors: dict[str, dict[str, None]] = {name: {} for name in ranked}
    for relation in relations:
        left, right = relation["from_table"], relation["to_table"]
        neighbors[left][right] = None
        neighbors[right][left] = None

    targets = anchors if len(anchors) > 1 else matches
    remaining = set(targets)
    paths: set[frozenset[str]] = set()
    bridges = dict.fromkeys(targets)
    for root in targets:
        if root not in remaining:
            continue
        remaining.remove(root)
        parents: dict[str, str | None] = {root: None}
        frontier = deque([root])
        while frontier and remaining:
            name = frontier.popleft()
            for other in neighbors[name]:
                if other in parents:
                    continue
                parents[other] = name
                frontier.append(other)
                if other in remaining:
                    remaining.remove(other)
                    child = other
                    while (parent := parents[child]) is not None:
                        edge = frozenset((child, parent))
                        if edge in paths:
                            break
                        paths.add(edge)
                        bridges[parent] = None
                        child = parent

    ordered = bridges.copy()
    ordered.update(dict.fromkeys(matches))
    frontier = deque(ordered)
    while frontier:
        for other in neighbors[frontier.popleft()]:
            if other not in ordered:
                ordered[other] = None
                frontier.append(other)
    return list(ordered), paths


def _size(value) -> int:
    return len(dumps(value, ensure_ascii=False)) + 2


def _column_structure(column: dict) -> dict:
    structure = {key: column[key] for key in ("name", "type", "nullable", "key")}
    if len(structure["type"]) > 128:
        structure["type"] = structure["type"].split("(", 1)[0][:128]
    return structure


class _SchemaSelection:
    def __init__(self, max_chars: int):
        self.remaining = max_chars - _size({"tables": [], "relations": []})
        self.columns: dict[str, dict[str, dict]] = {}
        self.relations: list[dict] = []

    def include(self, fields: dict[str, list[dict]], relation: dict | None = None) -> None:
        additions = {}
        for name, columns in fields.items():
            existing = self.columns.get(name, {})
            additions[name] = {field["name"]: field for field in columns if field["name"] not in existing}
        cost = sum(_size(field) for columns in additions.values() for field in columns.values())
        cost += sum(
            _size({"name": name, "columns": [], "columns_truncated": True}) for name in fields if name not in self.columns
        )
        cost += _size(relation) if relation is not None else 0
        if cost <= self.remaining:
            self.remaining -= cost
            for name, columns in additions.items():
                self.columns.setdefault(name, {}).update(columns)
            if relation is not None:
                self.relations.append(relation)

    def include_field(self, table: str, field: dict) -> None:
        columns = self.columns[table]
        previous = columns.get(field["name"])
        cost = _size(field) - (_size(previous) if previous else 0)
        if cost <= self.remaining:
            self.remaining -= cost
            columns[field["name"]] = field

    def include_notes(self, entry: dict, original: dict, properties: tuple[str, ...]) -> None:
        for key in properties:
            if key in original and key not in entry:
                cost = _size({key: original[key]})
                if cost <= self.remaining:
                    self.remaining -= cost
                    entry[key] = original[key]


def _fit_import_schema(
    tables: dict[str, dict], relations: list[dict], ranked: list[str], scores: dict[str, int],
    explicit_tables: set[str], max_chars: int,
) -> PromptSchema:
    relevance = {name: score for name, score in scores.items() if score > 0}
    links = defaultdict(list)
    for relation in relations:
        left, right = relation["from_table"], relation["to_table"]
        links[left].append((right, relation))
        if right != left:
            links[right].append((left, relation))
        for matched, neighbor in ((left, right), (right, left)):
            if scores[matched] > 0:
                relevance[neighbor] = max(relevance.get(neighbor, 0), scores[matched] // 2, 1)

    ordered = sorted((name for name in ranked if name in relevance), key=lambda name: (
        name not in explicit_tables, -relevance[name], -scores[name],
    ))[:MAX_IMPORT_DETAILED_TABLES]
    remaining = max_chars - _size({"tables": [], "relations": []})
    selected = set()
    detailed_tables = []
    detailed_relations = []
    for name in ordered:
        table = tables[name]
        attached = [relation for other, relation in links[name] if other == name or other in selected]
        relation_cost = sum(map(_size, attached))
        cost = _size(table) + relation_cost
        if cost > remaining:
            # Trim optional metadata before omitting a table, keeping its field list intact.
            table = {"name": name, "columns": [_column_structure(field) for field in table["columns"]]}
            cost = _size(table) + relation_cost
        if cost <= remaining:
            remaining -= cost
            selected.add(name)
            detailed_tables.append(table)
            detailed_relations.extend(attached)
    return PromptSchema(detailed_tables, detailed_relations, True, len(tables))


def _fit_schema(
    tables: dict[str, dict], relations: list[dict], scores: dict[str, int], column_scores: dict[str, dict[str, int]],
    explicit_tables: set[str], *, strict_matches: bool, max_chars: int,
) -> PromptSchema:
    ranked = sorted(tables, key=lambda name: (name not in explicit_tables, -scores[name], name.casefold(), name))
    full_size = _size({"tables": [], "relations": []}) + sum(map(_size, tables.values())) + sum(map(_size, relations))
    full_fits = full_size <= max_chars
    if strict_matches and not full_fits:
        return _fit_import_schema(tables, relations, ranked, scores, explicit_tables, max_chars)

    matches = [name for name in ranked if scores[name] >= 8] or ranked[:1]
    anchors = [name for name in ranked if name in explicit_tables]
    ordered, paths = _table_order(ranked, matches, anchors, relations)
    related = set(ordered)
    keep_unmatched = full_fits or len(tables) <= LARGE_SQL_TABLE_COUNT or not any(scores.values())
    ordered.extend(name for name in ranked if name not in related and (keep_unmatched or scores[name] > 0))
    if full_fits:
        return PromptSchema([tables[name] for name in ordered], relations, False, len(tables))
    if len(tables) > LARGE_SQL_TABLE_COUNT:
        ordered = ordered[:MAX_SQL_DETAILED_TABLES]
        scope = set(ordered)
        relations = [relation for relation in relations if relation["from_table"] in scope and relation["to_table"] in scope]
        matches = [name for name in matches if name in scope]
        anchors = [name for name in anchors if name in scope]

    selection = _SchemaSelection(max_chars)
    fields = {name: sorted(tables[name]["columns"], key=lambda field: (
        -column_scores[name][field["name"]], field["key"] != "PRI",
    )) for name in ordered}
    field_lookup = {name: {field["name"]: field for field in columns} for name, columns in fields.items()}
    entries = {name: {"name": name} for name in ordered}
    originals = {relation_identity(relation): relation for relation in relations}

    def include_table(name: str) -> None:
        if name not in selection.columns and fields[name]:
            selection.include({name: [_column_structure(fields[name][0])]})

    def include_relation(relation: dict) -> None:
        left, right = relation["from_table"], relation["to_table"]
        columns: dict[str, list[dict]] = {left: [], right: []}
        for pair in relation["columns"]:
            columns[left].append(_column_structure(field_lookup[left][pair["from_column"]]))
            columns[right].append(_column_structure(field_lookup[right][pair["to_column"]]))
        # A relationship and all of its join columns are kept together.
        selection.include(columns, {key: value for key, value in relation.items() if key != "description"})

    positions = {name: index for index, name in enumerate(ordered)}
    path_relations = []
    nearby_relations = defaultdict(list)
    for relation in relations:
        left, right = relation["from_table"], relation["to_table"]
        if frozenset((left, right)) in paths:
            path_relations.append(relation)
        else:
            nearby_relations[max(positions[left], positions[right])].append(relation)
    path_relations.sort(key=lambda relation: min(positions[relation["from_table"]], positions[relation["to_table"]]))

    for name in anchors or matches[:1]:
        include_table(name)
    for relation in path_relations:
        include_relation(relation)
    for relation in selection.relations:
        selection.include_notes(relation, originals[relation_identity(relation)], ("description",))
    for name in matches:
        if name in selection.columns:
            selection.include_notes(entries[name], tables[name], ("description", "aliases"))
            for field in fields[name]:
                if column_scores[name][field["name"]] or field["name"] in selection.columns[name] or field["key"] == "PRI":
                    selection.include_field(name, field)
    for index, name in enumerate(ordered):
        for relation in nearby_relations.get(index, ()):
            include_relation(relation)
        include_table(name)
    for relation in selection.relations:
        selection.include_notes(relation, originals[relation_identity(relation)], ("description",))

    result = []
    for name in ordered:
        if name not in selection.columns:
            continue
        entry = entries[name]
        selection.include_notes(entry, tables[name], ("description", "aliases"))
        for field in fields[name]:
            selection.include_field(name, field)
        entry["columns"] = list(selection.columns[name].values())
        if len(entry["columns"]) < len(fields[name]):
            entry["columns_truncated"] = True
        result.append(entry)
    return PromptSchema(result, selection.relations, True, len(tables))


def build_prompt_schema(
    catalog: dict, knowledge: KnowledgeContent, description: str, focused: str | None,
    *, strict_matches: bool = False, max_chars: int = MAX_CONTEXT_CHARS,
) -> PromptSchema:
    query = description.casefold()
    terms = _terms(query)
    tables = _enrich_tables(catalog, knowledge)
    relations = _valid_relations(catalog, knowledge, tables)
    scores, column_scores = {}, {}
    explicit_tables = set()
    for name, table in tables.items():
        fields = _score_columns(table["columns"], query, terms)
        column_scores[name] = fields
        mentions_name = _mentions(query, name)
        mentions_alias = any(_mentions(query, alias) for alias in table.get("aliases", []))
        if name == focused or mentions_name or mentions_alias:
            explicit_tables.add(name)
        scores[name] = (
            200 * (name == focused) + 140 * mentions_name + 100 * mentions_alias
            + min(35, 5 * len(terms & _terms(name + " " + table.get("description", ""))))
            + min(50, sum(sorted(fields.values(), reverse=True)[:3]))
        )
    relation_scores: dict[str, int] = {}
    for relation in relations:
        overlap = len(terms & _terms(relation.get("description", "")))
        for name in (relation["from_table"], relation["to_table"]):
            relation_scores[name] = max(relation_scores.get(name, 0), min(40, 5 * overlap))
    for name, score in relation_scores.items():
        scores[name] += score
    return _fit_schema(tables, relations, scores, column_scores, explicit_tables,
                       strict_matches=strict_matches, max_chars=max_chars)
