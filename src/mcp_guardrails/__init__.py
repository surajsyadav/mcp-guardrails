"""An MCP server with per-key access control, hashed expiring API keys, an audit log of every
tool call, and a check that flags numbers not backed by tool results."""

from .grounding import GroundingReport, check_answer
from .server import TOOL_GROUPS, build_server
from .store import Principal, Store

__all__ = ["TOOL_GROUPS", "GroundingReport", "Principal", "Store", "build_server", "check_answer"]
__version__ = "0.1.0"
