from .auth import app as auth_app
from .completion import app as completion_app
from .config import app as config_app
from .download import download
from .failed import app as failed_app
from .history import app as history_app
from .search import search

__all__ = [
    "auth_app",
    "completion_app",
    "config_app",
    "download",
    "failed_app",
    "history_app",
    "search",
]
