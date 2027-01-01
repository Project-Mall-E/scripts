import logging
import os
import sys
from datetime import datetime
from pathlib import Path

LOG_DIR_ENV = "MALL_E_LOG_DIR"
DEFAULT_LOG_DIR = "logs"


def resolve_log_dir(log_dir: str | None = None) -> Path:
    """Pick the log directory: argument, then MALL_E_LOG_DIR, then ./logs (outside the package)."""
    return Path(log_dir or os.environ.get(LOG_DIR_ENV) or DEFAULT_LOG_DIR)


def setup_logging(
    log_file: str | None = None,
    level: int = logging.INFO,
    include_console: bool = True,
    log_dir: str | None = None,
) -> None:
    """
    Configure logging for the discovery system.

    Args:
        log_file: Path to log file. If None, uses 'discovery_{date}.log' in log_dir
        log_dir: Directory for the default log file (see resolve_log_dir)
        level: Logging level
        include_console: Whether to also log to console
    """
    if log_file is None:
        directory = resolve_log_dir(log_dir)
        directory.mkdir(parents=True, exist_ok=True)
        log_file = str(directory / f"discovery_{datetime.now():%Y%m%d}.log")

    handlers: list[logging.Handler] = []

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(level)
    file_formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    file_handler.setFormatter(file_formatter)
    handlers.append(file_handler)

    if include_console:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setLevel(level)
        console_formatter = logging.Formatter("%(levelname)-8s | %(name)s | %(message)s")
        console_handler.setFormatter(console_formatter)
        handlers.append(console_handler)

    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
        old.close()
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str) -> logging.Logger:
    """Get a logger instance with the given name."""
    return logging.getLogger(name)
