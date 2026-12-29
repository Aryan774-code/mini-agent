"""mini-agent: a minimal tool-calling agent framework."""

from .agent import Agent, AgentResult
from .approval import Approver, Decision
from .memory import ConversationMemory
from .tools import Tool, ToolError, ToolRegistry, tool
from .trace import Trace, TraceEvent
from .types import Message, ModelRequest, ModelResponse, ToolCall, ToolResult

__version__ = "0.3.0"

__all__ = [
    "Agent",
    "AgentResult",
    "Approver",
    "ConversationMemory",
    "Decision",
    "Message",
    "ModelRequest",
    "ModelResponse",
    "Tool",
    "ToolCall",
    "ToolError",
    "ToolRegistry",
    "ToolResult",
    "Trace",
    "TraceEvent",
    "tool",
]
