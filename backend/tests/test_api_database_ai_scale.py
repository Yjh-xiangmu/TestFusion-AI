import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app import api_ai_drafts, api_databases
from app.ai_config import ModelCredential
from app.api import ApiError
from app.api_database_knowledge import KnowledgeContent, build_prompt_schema
from app.api_database_knowledge_import import (
    SOURCE_SECTION_CHARS, KnowledgeImportInput, KnowledgeSourceInput, prepare_knowledge_source,
)


def _catalog(table_count=146):
    names = ["orders", "payments", "audit_archive", *(f"unrelated_ledger_{index:03}" for index in range(table_count - 3))]
    tables = [{"name": name, "columns": [
        {"name": field, "type": "int", "key": "PRI" if field == "id" else "", "nullable": False}
        for field in ("id", "owner_link", *(f"attribute_{index}" for index in range(6)))
    ]} for name in names]
    relations = [{
        "from_table": child, "to_table": parent, "source": "foreign_key", "name": f"fk_{child}",
        "columns": [{"from_column": "owner_link", "to_column": "id"}],
    } for child, parent in (("payments", "orders"), ("audit_archive", "payments"))]
    return {"tables": tables, "foreign_keys": relations, "mysql_version": "8.0.26"}


def test_large_import_excludes_unrelated_tables_and_second_hop_fields():
    catalog = _catalog()
    knowledge = KnowledgeContent()
    result = build_prompt_schema(catalog, knowledge, "orders 的业务说明", None, strict_matches=True, max_chars=14_000)
    assert result.limited and result.total_tables == 146
    assert result.tables == catalog["tables"][:2]
    assert result.relations == catalog["foreign_keys"][:1]
    no_match = build_prompt_schema(catalog, knowledge, "文档只有中文业务叫法", None, strict_matches=True, max_chars=14_000)
    assert no_match.limited and not no_match.tables and not no_match.relations

    small = _catalog(4)
    complete = build_prompt_schema(small, knowledge, "orders 的业务说明", None, strict_matches=True, max_chars=14_000)
    assert not complete.limited
    assert {item["name"] for item in complete.tables} == {item["name"] for item in small["tables"]}
    assert complete.relations == small["foreign_keys"]


def test_large_schema_caps_import_and_sql_detail_at_different_sizes():
    catalog = _catalog()
    many_matches = " ".join(table["name"] for table in catalog["tables"][3:31])
    schema = build_prompt_schema(catalog, KnowledgeContent(), many_matches, None, strict_matches=True, max_chars=14_000)
    assert len(schema.tables) == 20 and all(len(table["columns"]) == 8 for table in schema.tables)
    assert len(json.dumps({"tables": schema.tables, "relations": schema.relations}, ensure_ascii=False)) <= 14_000

    sql = build_prompt_schema(catalog, KnowledgeContent(), many_matches, None)
    assert len(sql.tables) == 25 and sql.total_tables == 146 and sql.limited
    assert {table["name"] for table in sql.tables} <= set(many_matches.split())


@pytest.mark.parametrize("separator, heading", [("\n\n", "payment fields"), ("\n", "## payment fields")])
def test_document_source_prefers_section_boundary_over_later_line(separator, heading):
    first = "订单详情\n" + "甲" * 1700
    second = heading + "\n" + ("付款状态取值说明\n" * 200)
    source = prepare_knowledge_source(KnowledgeSourceInput(scope_key="0" * 64, text=first + separator + second))
    assert source.sections[0] == first
    assert heading in source.sections[1]
    assert all(0 < len(section) <= SOURCE_SECTION_CHARS for section in source.sections)


def test_dictionary_with_146_table_sections_larger_than_old_source_limit_is_accepted():
    names = [f"table_{index:03}" for index in range(146)]
    document = "\n\n".join(f"## {name}\n" + "字段释义。" * 200 for name in names)
    assert 120_000 < len(document) < 300_000
    source = prepare_knowledge_source(KnowledgeSourceInput(scope_key="0" * 64, text=document))
    assert all(any(name in section for section in source.sections) for name in names)
    assert all(0 < len(section) <= SOURCE_SECTION_CHARS for section in source.sections)


def test_database_ai_routes_send_table_name_roster_and_use_their_timeouts(monkeypatch):
    catalog = _catalog(326)
    calls = {}
    db = SimpleNamespace(rollback=lambda: None)
    session = SimpleNamespace(user_id=7)
    request = SimpleNamespace(state=SimpleNamespace(request_id="fixture-model-request"))
    monkeypatch.setattr(api_databases, "_owned_database", lambda *args: object())
    monkeypatch.setattr(api_databases, "check_knowledge_scope", lambda *args: None)
    monkeypatch.setattr(api_databases, "_database_credentials", lambda *args: SimpleNamespace(
        target=SimpleNamespace(database_name="synthetic_catalog"),
    ))
    monkeypatch.setattr(api_databases, "read_knowledge", lambda *args: KnowledgeContent())
    monkeypatch.setattr(api_databases, "project_database_knowledge_schema", lambda *args: catalog)

    def model(db, owner, model_id, request_id, event, prompt, data, timeout):
        calls[event] = (data, timeout)
        if event == "api_db_knowledge_document_draft":
            assert "schema.all_table_names" in prompt
            return {"table_notes": [{"name": "orders", "description": "订单主表"}], "relations": [], "unmatched": []}, ""
        return {"sql": "SELECT COUNT(*) FROM orders"}, ""

    monkeypatch.setattr(api_databases, "structured_model_call", model)
    draft = api_databases.database_knowledge_import_preview(
        1, 2, KnowledgeImportInput(scope_key="0" * 64, model_config_id=3, section="采购销售业务主体"), db, session, request,
    )
    assert draft.table_notes[0].name == "orders"
    payload, timeout = calls["api_db_knowledge_document_draft"]
    assert timeout == 300
    assert payload["schema"]["tables"] == []
    assert payload["schema"]["all_table_names"] == [table["name"] for table in catalog["tables"][:300]]

    drafted_sql = api_databases.ai_sql_draft(1, 2, api_databases.AiSqlInput(
        model_config_id=3, description="统计 orders 总数",
    ), db, session, request)
    assert drafted_sql.sql == "SELECT COUNT(*) FROM orders"
    assert calls["api_db_sql_draft"][1] == 240


def test_model_timeout_logs_size_and_event_without_input_or_credentials(monkeypatch, caplog):
    credential = ModelCredential("deepseek", "deepseek-v4-pro", "fixture-secret-key", b"")
    db = SimpleNamespace(add=lambda item: None, commit=lambda: None)
    payload = {"document": "示例文档正文"}
    monkeypatch.setattr(api_ai_drafts, "get_model_credential", lambda *args: credential)

    async def timeout(*args, **kwargs):
        raise asyncio.TimeoutError

    monkeypatch.setattr(api_ai_drafts, "bounded_chat_json", timeout)
    with pytest.raises(ApiError) as error:
        api_ai_drafts.structured_model_call(db, 7, 3, "fixture-model-request", "api_db_knowledge_document_draft", "提取", payload, 300)
    assert error.value.status == 504 and error.value.code == "API_AI_TIMEOUT"
    assert "event=api_db_knowledge_document_draft timeout_seconds=300" in caplog.text
    assert f"request_chars={len(json.dumps(payload, ensure_ascii=False))}" in caplog.text
    assert "request_id=fixture-model-request" in caplog.text
    assert "示例文档正文" not in caplog.text and "fixture-secret-key" not in caplog.text


def test_deepseek_v4_chat_keeps_provider_default_thinking(monkeypatch):
    sent = {}

    def reply(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "reasoning_content": "fixture", "content": '{"table_notes":[],"relations":[],"unmatched":[]}',
        }}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(api_ai_drafts.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(reply), **kwargs,
    ))
    credential = ModelCredential("deepseek", "deepseek-v4-pro", "fixture-only", b"")
    result = asyncio.run(api_ai_drafts.bounded_chat_json(credential, "请生成 JSON", {"document": "合成示例"}, timeout=300))
    assert result == {"table_notes": [], "relations": [], "unmatched": []}
    assert sent["model"] == "deepseek-v4-pro"
    assert not {"thinking", "reasoning_effort", "response_format", "max_tokens"}.intersection(sent)
