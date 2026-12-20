"""forest: offline desktop app for personal networking notes."""

try:
    # written by packaging/version.py stamp when a package is built
    from forest._version import version as __version__
except ImportError:  # running from a checkout nobody stamped
    __version__ = "0.0.0-dev"
