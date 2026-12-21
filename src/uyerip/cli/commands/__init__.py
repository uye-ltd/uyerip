from .auth import app as auth_app
from .completion import app as completion_app
from .config import app as config_app
from .download import download
from .history import app as history_app
from .retry import retry
from .search import search
from .spotify import app as spotify_app

__all__ = [
    "auth_app",
    "completion_app",
    "config_app",
    "download",
    "history_app",
    "retry",
    "search",
    "spotify_app",
]
