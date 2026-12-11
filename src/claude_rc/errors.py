"""Errors that reach the user as a one-line message, without a traceback."""


class ClaudeRcError(Exception):
    """A failure the user can act on; the CLI prints it and exits non-zero."""


class ConfigError(ClaudeRcError):
    """The config file is missing, unsafe or invalid, or names something that does not exist."""
