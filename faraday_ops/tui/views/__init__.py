"""Console views."""
from .agents import AgentsView
from .automations import AutomationsView
from .base import ConsoleView, ReadOnlyView
from .chat import ChatView
from .editor import EditorView
from .logs import LogsView
from .mcp import McpView
from .plugins import PluginsView
from .runs import RunsView
from .settings import SettingsView
from .work import WorkView

__all__ = [
    "AgentsView",
    "AutomationsView",
    "ChatView",
    "ConsoleView",
    "EditorView",
    "LogsView",
    "McpView",
    "PluginsView",
    "ReadOnlyView",
    "RunsView",
    "SettingsView",
    "WorkView",
]
