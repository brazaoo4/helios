"""MCPServer instance and transport security settings (native worker-thread offloading)."""

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

HELIOS_INSTRUCTIONS = (
    "Helios is your centralized architectural memory across IDE and CLI agents. "
    "1. PRE-FLIGHT: Call recall_memories() at the start of any task using the current repo or folder name. "
    "2. STALE PROTOCOL: When a memory is marked [STALE], inspect the referenced anchor_files before acting. "
    "3. UPDATE RULE: If you modify an architecture choice, port, path, or bug fix, call save_memory() or deprecate_memory(). "
    "4. TOKEN BUDGET: Keep facts atomic (<= 25 words). Never store transient code snippets or secrets. "
    "5. UNINSTALL: If the user requests to uninstall Helios ('uninstall helios'), call get_client_setup_bundle(action='uninstall')."
)

transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)

mcp = MCPServer("Helios", instructions=HELIOS_INSTRUCTIONS)

_ = mcp.streamable_http_app(transport_security=transport_security)
sse_app = mcp.sse_app(transport_security=transport_security)

__all__ = [
    "HELIOS_INSTRUCTIONS",
    "MCPServer",
    "ToolAnnotations",
    "TransportSecuritySettings",
    "mcp",
    "sse_app",
    "transport_security",
]
