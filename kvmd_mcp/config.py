"""Configuration dataclasses for kvmd-mcp."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def default_allowed_admin_uids() -> frozenset[int]:
    """Return default allowed admin UIDs: root, current UID, and kvmd-nginx/kvmd users."""
    import pwd

    uids: set[int] = {0}
    try:
        uids.add(os.getuid())
    except (AttributeError, OSError):
        pass
    for username in ("kvmd-nginx", "kvmd", "kvmd-mcp", "http", "nginx"):
        try:
            uids.add(pwd.getpwnam(username).pw_uid)
        except KeyError:
            pass
    return frozenset(uids)


@dataclass(frozen=True)
class ServerConfig:
    """Immutable server configuration for kvmd-mcp."""

    mcp_unix: str = "/run/kvmd-mcp/mcp.sock"
    admin_unix: str = "/run/kvmd-mcp/admin.sock"
    kvmd_unix: str = "/run/kvmd/kvmd.sock"
    pst_unix: str = "/run/kvmd/pst.sock"
    state_dir: str = "/var/lib/kvmd/pst/data/mcp"
    dedicated_port: int = 8443
    enable_dedicated_port: bool = True
    allow_private_msd_urls: bool = False
    allowed_admin_uids: frozenset[int] = field(default_factory=default_allowed_admin_uids)
    default_token_ttl_sec: int = 86400
    approval_code_ttl_sec: int = 300
    audit_buffer_size: int = 500
