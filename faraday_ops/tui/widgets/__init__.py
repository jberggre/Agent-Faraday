"""Console widgets."""
from .approval import ApprovalScreen
from .command_palette import CommandPalette, PaletteCommand
from .composer import ComposerInput
from .header import ConsoleHeader
from .history_search import HistorySearch, reverse_matches
from .status import StatusLine
from .tool_card import ToolCard
from .wallpaper import Wallpaper, WallpaperPanel, WallpaperScene

__all__ = [
    "ApprovalScreen",
    "CommandPalette",
    "ComposerInput",
    "ConsoleHeader",
    "HistorySearch",
    "PaletteCommand",
    "StatusLine",
    "ToolCard",
    "Wallpaper",
    "WallpaperPanel",
    "WallpaperScene",
    "reverse_matches",
]
