"""Safe environment-variable parsing."""
import os


def env_int(name: str, default: int = 0) -> int:
    """Return the variable as int; unset or blank values give the default."""
    value = os.getenv(name, "").strip()
    return int(value) if value else default
