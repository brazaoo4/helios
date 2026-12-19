"""Tests for FastMCP tool registry, schema definitions, annotations, and async offloading."""

import asyncio

import pytest

from src.server import mcp, save_memory


def test_fastmcp_tool_schema_descriptions():
    tools = asyncio.run(mcp.list_tools())
    tool_map = {t.name: t for t in tools}

    # Verify all expected tools are registered
    expected_tools = {
        "recall_memories",
        "save_memory",
        "deprecate_memory",
        "recall_history",
        "revalidate_memories",
        "distill_memories",
        "manage_scope_alias",
        "export_bundle",
        "manage_git_webhooks",
        "get_client_setup_bundle",
        "manage_server_config",
    }
    assert expected_tools.issubset(set(tool_map.keys()))

    # Inspect distill_memories schema
    distill_tool = tool_map["distill_memories"]
    distill_props = distill_tool.input_schema.get("properties", {})
    assert "scope" in distill_props
    assert "action" in distill_props
    assert "dry_run" in distill_props
    assert "stale_age_days" in distill_props

    # Inspect manage_server_config schema
    cfg_tool = tool_map["manage_server_config"]
    cfg_props = cfg_tool.input_schema.get("properties", {})
    assert "action" in cfg_props
    assert "key" in cfg_props
    assert "value" in cfg_props

    # Inspect manage_git_webhooks schema
    gw_tool = tool_map["manage_git_webhooks"]
    gw_props = gw_tool.input_schema.get("properties", {})
    assert "action" in gw_props
    assert "repos" in gw_props
    assert "include_forks" in gw_props

    # Inspect get_client_setup_bundle schema
    setup_tool = tool_map["get_client_setup_bundle"]
    setup_props = setup_tool.input_schema.get("properties", {})
    assert "client" in setup_props
    assert "os_platform" in setup_props
    assert "instance_role" in setup_props
    assert "action" in setup_props

    # Inspect save_memory's schema
    save_tool = tool_map["save_memory"]
    schema = save_tool.input_schema
    properties = schema.get("properties", {})

    # content description MUST contain 25-word limit notice
    content_prop = properties.get("content", {})
    assert "STRICT LIMIT: MUST be <= 25 words" in content_prop.get("description", "")

    # category description and enum
    cat_prop = properties.get("category", {})
    assert set(cat_prop.get("enum", [])) == {"rule", "fact", "preference", "episodic"}
    assert "guardrails" in cat_prop.get("description", "")

    # scope description
    scope_prop = properties.get("scope", {})
    assert "homelab" in scope_prop.get("description", "")

    # anchor_files description
    anchors_prop = properties.get("anchor_files", {})
    assert "docker-compose.yml" in anchors_prop.get("description", "")

    # replaces_id description
    replaces_prop = properties.get("replaces_id", {})
    assert "supersede" in replaces_prop.get("description", "")

    # Inspect recall_memories schema
    recall_tool = tool_map["recall_memories"]
    recall_props = recall_tool.input_schema.get("properties", {})
    assert "category" in recall_props
    assert "status_filter" in recall_props
    assert "drift status" in recall_props["status_filter"].get("description", "")

    # Inspect revalidate_memories schema
    reval_tool = tool_map["revalidate_memories"]
    reval_props = reval_tool.input_schema.get("properties", {})
    assert "memory_ids" in reval_props
    assert "stale memory IDs" in reval_props["memory_ids"].get("description", "")


@pytest.mark.anyio
async def test_fastmcp_async_call_thread_offloading():
    save_memory(scope="global", category="rule", content="Always offload sync tools to worker thread")
    res = await mcp.call_tool("recall_memories", {"scope": "global", "query": "offload"})
    assert res is not None
    # Output contains the rule
    content_text = res.content[0].text
    assert "Always offload sync tools" in content_text


def test_all_mcp_tools_declare_four_boolean_annotations():
    tools = mcp._tool_manager.list_tools()
    assert len(tools) == 11

    expected_annotations = {
        "distill_memories": {
            "read_only_hint": False,
            "destructive_hint": True,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "recall_memories": {
            "read_only_hint": True,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "recall_history": {
            "read_only_hint": True,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "get_client_setup_bundle": {
            "read_only_hint": True,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "export_bundle": {
            "read_only_hint": False,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "save_memory": {
            "read_only_hint": False,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "revalidate_memories": {
            "read_only_hint": False,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "manage_server_config": {
            "read_only_hint": False,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "deprecate_memory": {
            "read_only_hint": False,
            "destructive_hint": True,
            "idempotent_hint": True,
            "open_world_hint": False,
        },
        "manage_scope_alias": {
            "read_only_hint": False,
            "destructive_hint": True,
            "idempotent_hint": False,
            "open_world_hint": False,
        },
        "manage_git_webhooks": {
            "read_only_hint": False,
            "destructive_hint": True,
            "idempotent_hint": False,
            "open_world_hint": True,
        },
    }

    assert {t.name for t in tools} == set(expected_annotations.keys())

    for tool in tools:
        assert tool.annotations is not None, f"Tool {tool.name} missing annotations"
        assert isinstance(tool.annotations.read_only_hint, bool), f"{tool.name}.read_only_hint is not bool"
        assert isinstance(tool.annotations.destructive_hint, bool), f"{tool.name}.destructive_hint is not bool"
        assert isinstance(tool.annotations.idempotent_hint, bool), f"{tool.name}.idempotent_hint is not bool"
        assert isinstance(tool.annotations.open_world_hint, bool), f"{tool.name}.open_world_hint is not bool"

        expected = expected_annotations[tool.name]
        assert tool.annotations.read_only_hint is expected["read_only_hint"]
        assert tool.annotations.destructive_hint is expected["destructive_hint"]
        assert tool.annotations.idempotent_hint is expected["idempotent_hint"]
        assert tool.annotations.open_world_hint is expected["open_world_hint"]


def test_all_mcp_tools_have_rich_tdqs_descriptions():
    """Verify that all 11 MCP tools have rich, multi-sentence TDQS descriptions with usage routing."""
    tools = mcp._tool_manager.list_tools()
    assert len(tools) == 11

    for tool in tools:
        desc = (tool.description or "").strip()
        assert len(desc) > 80, f"Tool {tool.name} description is too short for TDQS: {desc}"
        assert "Use " in desc, f"Tool {tool.name} description lacks explicit sibling usage routing: {desc}"
        assert "AUDN Write Gate" not in desc, f"Tool {tool.name} contains internal jargon"

