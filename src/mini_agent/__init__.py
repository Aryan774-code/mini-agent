"""mini-agent: a minimal tool-calling agent framework."""

from .agent import Agent, AgentResult
from .memory import ConversationMemory
from .tools import Tool, ToolError, ToolRegistry, tool
from .trace import Trace
from .types import Message, ModelRequest, ModelResponse, ToolCall, ToolResult

__version__ = "0.1.0"

__all__ = [
    "Agent",
    "AgentResult",
    "ConversationMemory",
    "Message",
    "ModelRequest",
    "ModelResponse",
    "Tool",
    "ToolCall",
    "ToolError",
    "ToolRegistry",
    "ToolResult",
    "Trace",
    "tool",
]
