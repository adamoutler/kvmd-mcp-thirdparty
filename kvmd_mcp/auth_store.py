"""Cryptographic authentication store, PKCE S256, and kvmd-pst persistence."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import aiohttp

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.errors import (
    RateLimitedError,
    UnauthorizedError,
    ValidationError,
)
from kvmd_mcp.scopes import (
    expand_scopes,
    validate_scopes,
)

# Crockford Base32 alphabet: 32 chars, omitting I, L, O, U
CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

# Token prefixes
OAT_PREFIX = "pikvm_mcp_oat_"
PAT_PREFIX = "pikvm_mcp_pat_"
RT_PREFIX = "pikvm_mcp_rt_"


def _append_query_params(url: str, params: dict[str, str]) -> str:
    """Safely append query parameters to an existing URL."""
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing.update({k: v for k, v in params.items() if v is not None})
    return urlunparse(parsed._replace(query=urlencode(existing)))

# Validation patterns
PKCE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
PKCE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")


def normalize_crockford_code(raw: str) -> str:
    """Normalize Crockford Base32 approval code, mapping I/L->1 and O->0."""
    s = raw.strip().upper().replace("-", "").replace(" ", "")
    s = s.replace("I", "1").replace("L", "1").replace("O", "0")
    if len(s) != 12:
        raise ValidationError("code", f"Approval code must be 12 characters, got {len(s)}")
    for ch in s:
        if ch not in CROCKFORD_ALPHABET:
            raise ValidationError("code", f"Invalid character '{ch}' in Crockford Base32 code")
    return s


def format_crockford_code(s: str) -> str:
    """Format 12-char Crockford code as XXXX-XXXX-XXXX."""
    return f"{s[0:4]}-{s[4:8]}-{s[8:12]}"


class StorageBackend(Protocol):
    """Protocol for asynchronous token persistence backends."""

    async def load(self) -> dict[str, Any]:
        """Load stored authentication state."""
        ...

    async def save(self, data: dict[str, Any]) -> None:
        """Persist authentication state."""
        ...


class FileStorageBackend:
    """Atomic filesystem JSON storage backend with tmpfs read-only rootfs fallback."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._runtime_fallback = Path("/run/kvmd-mcp/tokens.json")

    async def load(self) -> dict[str, Any]:
        """Read and parse JSON from disk (checking runtime tmpfs fallback first if newer)."""
        for candidate in (self.path, self._runtime_fallback):
            if candidate.is_file():
                try:
                    content = candidate.read_text(encoding="utf-8")
                    if content.strip():
                        data = json.loads(content)
                        if isinstance(data, dict):
                            return data
                except Exception:
                    continue
        return {}

    def _write_atomic(self, target: Path, data: dict[str, Any]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_file = target.parent / f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        fd = os.open(str(temp_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with open(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(fd)
            os.replace(str(temp_file), str(target))
        except Exception:
            if temp_file.exists():
                temp_file.unlink(missing_ok=True)
            raise

    async def save(self, data: dict[str, Any]) -> None:
        """Atomically write JSON state (0o600), falling back to /run/kvmd-mcp on RO rootfs."""
        try:
            self._write_atomic(self.path, data)
        except OSError:
            try:
                self._write_atomic(self._runtime_fallback, data)
            except OSError:
                pass


class PstStorageBackend:
    """PiKVM persistent storage (kvmd-pst) backend over Unix domain WebSocket."""

    def __init__(
        self,
        pst_unix: str,
        subdir: str = "mcp",
        fallback_dir: Path | None = None,
    ) -> None:
        self.pst_unix = pst_unix
        self.subdir = subdir
        fallback_path = fallback_dir or Path("/var/lib/kvmd-mcp")
        self._fallback = FileStorageBackend(fallback_path / "tokens.json")

    async def load(self) -> dict[str, Any]:
        """Load from fallback file if present."""
        return await self._fallback.load()

    async def save(self, data: dict[str, Any]) -> None:
        """Connect to kvmd-pst websocket with a 1.0s timeout, falling back cleanly."""
        if not os.path.exists(self.pst_unix):
            await self._fallback.save(data)
            return

        try:
            async with asyncio.timeout(1.0):
                connector = aiohttp.UnixConnector(path=self.pst_unix)
                async with aiohttp.ClientSession(connector=connector) as session:
                    async with session.ws_connect("http://localhost/ws") as ws:
                        async for msg in ws:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                evt = json.loads(msg.data)
                                if (
                                    evt.get("event_type") == "storage"
                                    and evt.get("data", {}).get("write_allowed") is True
                                ):
                                    storage_path = Path(evt["data"]["path"])
                                    target_dir = storage_path / self.subdir
                                    target_dir.mkdir(parents=True, exist_ok=True)
                                    target_file = target_dir / "tokens.json"
                                    temp_file = (
                                        target_dir
                                        / f".tokens.{os.getpid()}.{secrets.token_hex(4)}.tmp"
                                    )
                                    fd = os.open(
                                        str(temp_file),
                                        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                                        0o600,
                                    )
                                    with open(fd, "w", encoding="utf-8") as f:
                                        json.dump(data, f, indent=2)
                                        f.flush()
                                        os.fsync(fd)
                                    os.replace(str(temp_file), str(target_file))
                                    await ws.close()
                                    return
        except Exception:
            pass
        await self._fallback.save(data)


class TokenBucketLimiter:
    """Per-IP sliding window rate limiter with oldest-idle LRU eviction."""

    def __init__(self, max_keys: int = 4096, window_sec: float = 60.0) -> None:
        self._max_keys = max_keys
        self._window_sec = window_sec
        self._failures: OrderedDict[str, list[float]] = OrderedDict()

    def record_failure(self, key: str) -> int:
        """Record a failure timestamp for key, evicting oldest if full."""
        now = time.time()
        cutoff = now - self._window_sec
        history = self._failures.get(key, [])
        history = [ts for ts in history if ts > cutoff]
        history.append(now)

        if key in self._failures:
            self._failures.move_to_end(key)
        self._failures[key] = history

        while len(self._failures) > self._max_keys:
            self._failures.popitem(last=False)

        return len(history)

    def get_failure_count(self, key: str) -> int:
        """Get number of failures within sliding window."""
        now = time.time()
        cutoff = now - self._window_sec
        history = self._failures.get(key, [])
        valid = [ts for ts in history if ts > cutoff]
        if len(valid) != len(history):
            self._failures[key] = valid
        return len(valid)

    def check_limit(self, key: str, max_failures: int = 5) -> None:
        """Raise RateLimitedError if key has reached or exceeded max failures."""
        count = self.get_failure_count(key)
        if count >= max_failures:
            raise RateLimitedError(retry_after_sec=int(self._window_sec))


@dataclass
class TokenRecord:
    """Active issued token stored securely by SHA-256 digest."""

    token_hash: str
    token_id: str
    token_prefix: str
    kind: str  # "oauth" | "bearer"
    label: str
    client_id: str
    scopes: tuple[str, ...]
    created_at: str
    expires_at: float  # 0.0 for never
    last_seen_at: str = ""
    last_ip: str = ""
    active_tool: str = ""
    call_count: int = 0
    denied_count: int = 0
    last_hid_call_ts: float = 0.0
    refresh_token_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize token metadata for persistence (never raw token)."""
        return {
            "token_hash": self.token_hash,
            "token_id": self.token_id,
            "token_prefix": self.token_prefix,
            "kind": self.kind,
            "label": self.label,
            "client_id": self.client_id,
            "scopes": list(self.scopes),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "last_seen_at": self.last_seen_at,
            "last_ip": self.last_ip,
            "active_tool": self.active_tool,
            "call_count": self.call_count,
            "denied_count": self.denied_count,
            "last_hid_call_ts": self.last_hid_call_ts,
            "refresh_token_hash": self.refresh_token_hash,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TokenRecord:
        """Deserialize from storage dictionary."""
        return cls(
            token_hash=d["token_hash"],
            token_id=d["token_id"],
            token_prefix=d["token_prefix"],
            kind=d["kind"],
            label=d.get("label", ""),
            client_id=d.get("client_id", ""),
            scopes=tuple(d.get("scopes", ())),
            created_at=d.get("created_at", ""),
            expires_at=float(d.get("expires_at", 0.0)),
            last_seen_at=d.get("last_seen_at", ""),
            last_ip=d.get("last_ip", ""),
            active_tool=d.get("active_tool", ""),
            call_count=int(d.get("call_count", 0)),
            denied_count=int(d.get("denied_count", 0)),
            last_hid_call_ts=float(d.get("last_hid_call_ts", 0.0)),
            refresh_token_hash=str(d.get("refresh_token_hash", "")),
        )


@dataclass
class TombstoneRecord:
    """24-hour revocation tombstone for a revoked token."""

    token_hash: str
    token_id: str
    token_prefix: str
    kind: str
    label: str
    client_id: str
    scopes: tuple[str, ...]
    revoked_at: str
    revoked_ts: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize tombstone for persistence."""
        return {
            "token_hash": self.token_hash,
            "token_id": self.token_id,
            "token_prefix": self.token_prefix,
            "kind": self.kind,
            "label": self.label,
            "client_id": self.client_id,
            "scopes": list(self.scopes),
            "revoked_at": self.revoked_at,
            "revoked_ts": self.revoked_ts,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TombstoneRecord:
        """Deserialize tombstone from dictionary."""
        return cls(
            token_hash=d["token_hash"],
            token_id=d["token_id"],
            token_prefix=d["token_prefix"],
            kind=d["kind"],
            label=d.get("label", ""),
            client_id=d.get("client_id", ""),
            scopes=tuple(d.get("scopes", ())),
            revoked_at=d["revoked_at"],
            revoked_ts=float(d.get("revoked_ts", 0.0)),
        )


@dataclass(frozen=True)
class ApprovalCodeRecord:
    """Pending Crockford Base32 One-Time Approval Code."""

    code_hmac: str
    scopes: tuple[str, ...]
    ttl_sec: int
    label: str
    created_at: float
    expires_at: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize approval code record (HMAC only, never raw code)."""
        return {
            "code_hmac": self.code_hmac,
            "scopes": list(self.scopes),
            "ttl_sec": self.ttl_sec,
            "label": self.label,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ApprovalCodeRecord:
        """Deserialize approval code record."""
        return cls(
            code_hmac=d["code_hmac"],
            scopes=tuple(d.get("scopes", ())),
            ttl_sec=int(d.get("ttl_sec", 300)),
            label=d.get("label", ""),
            created_at=float(d.get("created_at", 0.0)),
            expires_at=float(d.get("expires_at", 0.0)),
        )


@dataclass(frozen=True)
class ClientRecord:
    """OAuth 2.1 Dynamic Client Registration record."""

    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize client registration record."""
        return {
            "client_id": self.client_id,
            "client_name": self.client_name,
            "redirect_uris": list(self.redirect_uris),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ClientRecord:
        """Deserialize client registration record."""
        return cls(
            client_id=str(d["client_id"]),
            client_name=str(d.get("client_name", d["client_id"])),
            redirect_uris=tuple(str(u) for u in d.get("redirect_uris", ())),
            created_at=str(d.get("created_at", "")),
        )


@dataclass
class OAuthRequestRecord:
    """Pending OAuth authorization request awaiting approval."""

    req_id: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str
    requested_scopes: tuple[str, ...]
    state: str
    expires_at: float
    client_name: str = ""
    user_code: str = ""
    poll_token: str = ""
    status: str = "pending"  # "pending" | "approved" | "denied"
    redirect_url: str = ""
    auth_code: str = ""
    created_at: float = 0.0
    remote_ip: str = ""


@dataclass(frozen=True)
class AuthCodeRecord:
    """Issued single-use PKCE authorization code."""

    code: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    scopes: tuple[str, ...]
    ttl_sec: int
    expires_at: float


@dataclass
class PendingDeviceRequest:
    """Agent-initiated pending approval request."""

    pending_id: str
    poll_token: str
    client_name: str
    requested_scopes: tuple[str, ...]
    note: str
    remote_ip: str
    created_at: float
    expires_at: float
    status: str = "pending"  # "pending" | "approved" | "rejected"
    issued_token: str | None = None
    approved_scopes: tuple[str, ...] = field(default_factory=tuple)


class AuthStore:
    """Cryptographic authentication store, PKCE S256, and state manager."""

    def __init__(
        self,
        config: ServerConfig | None = None,
        storage: StorageBackend | None = None,
        audit: AuditBus | None = None,
    ) -> None:
        self.config = config or ServerConfig()
        self.storage = storage or FileStorageBackend(
            Path(self.config.state_dir) / "tokens.json"
        )
        self.audit = audit or AuditBus(maxlen=self.config.audit_buffer_size)
        self._lock = asyncio.Lock()
        self._boot_secret = secrets.token_bytes(32)

        # In-memory token indices (SHA-256 hash -> Record)
        self._tokens: dict[str, TokenRecord] = {}
        self._tombstones: dict[str, TombstoneRecord] = {}

        # Crockford Base32 approval codes (HMAC -> Record)
        self._approval_codes: dict[str, ApprovalCodeRecord] = {}
        self._global_failed_code_attempts: int = 0

        # OAuth 2.1 registries (bounded LRU)
        self._clients: OrderedDict[str, ClientRecord] = OrderedDict()  # max 128
        self._oauth_requests: dict[str, OAuthRequestRecord] = {}
        self._auth_codes: dict[str, AuthCodeRecord] = {}
        self._pending_requests: OrderedDict[str, PendingDeviceRequest] = OrderedDict()  # max 32
        self._last_issued_refresh_tokens: dict[str, str] = {}

        # Rate limiter
        self._rate_limiter = TokenBucketLimiter(max_keys=4096)

    async def initialize(self) -> None:
        """Load stored state from backend and sweep expired records."""
        async with self._lock:
            data = await self.storage.load()
            now = time.time()

            # Load tokens
            raw_tokens = data.get("tokens", {})
            for t_dict in raw_tokens.values():
                try:
                    record = TokenRecord.from_dict(t_dict)
                    # Retain non-expired or perpetual tokens
                    if record.expires_at == 0.0 or record.expires_at > now:
                        self._tokens[record.token_hash] = record
                except Exception:
                    continue

            # Load persistent HMAC secret and active approval codes across restarts
            saved_secret = data.get("boot_secret_hex")
            if isinstance(saved_secret, str) and len(saved_secret) == 64:
                try:
                    self._boot_secret = bytes.fromhex(saved_secret)
                except ValueError:
                    pass

            raw_codes = data.get("approval_codes", {})
            if isinstance(raw_codes, dict):
                for c_dict in raw_codes.values():
                    try:
                        c_rec = ApprovalCodeRecord.from_dict(c_dict)
                        if c_rec.expires_at > now:
                            self._approval_codes[c_rec.code_hmac] = c_rec
                    except Exception:
                        continue

            raw_clients = data.get("clients", {})
            if isinstance(raw_clients, dict):
                for cl_dict in raw_clients.values():
                    try:
                        cl_rec = ClientRecord.from_dict(cl_dict)
                        self._clients[cl_rec.client_id] = cl_rec
                    except Exception:
                        continue

            # Load tombstones (retained for 24 hours)
            cutoff_24h = now - 86400.0
            raw_tombstones = data.get("revoked_tombstones", {})
            for t_dict in raw_tombstones.values():
                try:
                    tomb = TombstoneRecord.from_dict(t_dict)
                    if tomb.revoked_ts > cutoff_24h:
                        self._tombstones[tomb.token_hash] = tomb
                except Exception:
                    continue

    async def _flush_storage(self) -> None:
        """Persist state to storage backend under lock (never plaintext tokens)."""
        now = time.time()
        data: dict[str, Any] = {
            "version": 1,
            "boot_secret_hex": self._boot_secret.hex(),
            "tokens": {h: t.to_dict() for h, t in self._tokens.items()},
            "revoked_tombstones": {h: t.to_dict() for h, t in self._tombstones.items()},
            "approval_codes": {
                h: c.to_dict()
                for h, c in self._approval_codes.items()
                if c.expires_at > now
            },
            "clients": {cid: cl.to_dict() for cid, cl in self._clients.items()},
        }
        await self.storage.save(data)

    # -------------------------------------------------------------------------
    # Token Minting, Verification & Revocation
    # -------------------------------------------------------------------------

    async def mint_bearer_token(
        self,
        label: str,
        scopes: Iterable[str],
        ttl_sec: int = 0,
        client_id: str = "static-admin",
    ) -> str:
        """Mint a static Bearer key (pikvm_mcp_pat_...) and persist securely."""
        clean_label = label.strip()
        if not clean_label or len(clean_label) > 64:
            raise ValidationError("label", "Label must be between 1 and 64 characters")

        valid_scopes = validate_scopes(expand_scopes(scopes))
        raw_token = f"{PAT_PREFIX}{secrets.token_urlsafe(32)}"
        token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        token_id = token_hash[:12]
        token_prefix = raw_token[:18] + "..."
        now_ts = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        expires_at = (now_ts + ttl_sec) if ttl_sec > 0 else 0.0

        record = TokenRecord(
            token_hash=token_hash,
            token_id=token_id,
            token_prefix=token_prefix,
            kind="bearer",
            label=clean_label,
            client_id=client_id,
            scopes=valid_scopes,
            created_at=now_iso,
            expires_at=expires_at,
        )

        async with self._lock:
            self._tokens[token_hash] = record
            await self._flush_storage()

        self.audit.publish(
            severity="info",
            category="BEARER_CREATED",
            message=f"Static Bearer token minted: {clean_label}",
            token_id=token_id,
            client_label=clean_label,
            detail={"token_id": token_id, "scopes": list(valid_scopes), "expires_at": expires_at},
        )
        return raw_token

    def verify_token(self, raw_token: str | None, remote_ip: str = "") -> TokenRecord:
        """Verify token in constant time against active records and 24h tombstones."""
        if not raw_token or not raw_token.strip():
            raise UnauthorizedError(reason="missing")

        token_str = raw_token.strip()
        if not (token_str.startswith(OAT_PREFIX) or token_str.startswith(PAT_PREFIX)):
            self.audit.publish(
                severity="warn",
                category="AUTH_REJECTED",
                message="Invalid token format",
                remote_ip=remote_ip,
            )
            raise UnauthorizedError(reason="invalid")

        raw_hash = hashlib.sha256(token_str.encode("ascii")).hexdigest()
        token_id_guess = raw_hash[:12]

        # 1. Check 24h revocation tombstones
        if raw_hash in self._tombstones:
            tomb = self._tombstones[raw_hash]
            self.audit.publish(
                severity="warn",
                category="AUTH_REJECTED",
                message=f"Revoked token used: {tomb.token_id}",
                token_id=tomb.token_id,
                client_label=tomb.label,
                remote_ip=remote_ip,
                detail={"revoked_at": tomb.revoked_at},
            )
            raise UnauthorizedError(reason="revoked", revoked_at=tomb.revoked_at)

        # 2. Look up in active tokens with constant-time comparison
        record: TokenRecord | None = None
        for h, rec in self._tokens.items():
            if hmac.compare_digest(h, raw_hash):
                record = rec
                break

        if record is None:
            self.audit.publish(
                severity="warn",
                category="AUTH_REJECTED",
                message=f"Unknown token: {token_id_guess}",
                remote_ip=remote_ip,
            )
            raise UnauthorizedError(reason="invalid")

        # 3. Check expiration
        now = time.time()
        if record.expires_at > 0.0 and now >= record.expires_at:
            self.audit.publish(
                severity="warn",
                category="AUTH_REJECTED",
                message=f"Expired token used: {record.token_id}",
                token_id=record.token_id,
                client_label=record.label,
                remote_ip=remote_ip,
            )
            raise UnauthorizedError(reason="expired")

        # 4. Update usage stats
        record.last_seen_at = datetime.now(timezone.utc).isoformat()
        record.last_ip = remote_ip
        record.call_count += 1
        return record

    def record_tool_call(self, token_id: str, tool_name: str, scope: str | None = None) -> None:
        """Record tool invocation and timestamp for HID activity tracking."""
        for rec in self._tokens.values():
            if rec.token_id == token_id:
                rec.active_tool = tool_name
                if scope in {"mouse", "keyboard", "touch"} or any(
                    hid in tool_name.lower() for hid in ["mouse", "keyboard", "key", "touch"]
                ):
                    rec.last_hid_call_ts = time.time()
                break

    async def revoke_token(self, token_id: str) -> bool:
        """Revoke a token by its token_id, tombstone for 24h, and emit audit event."""
        async with self._lock:
            target_hash: str | None = None
            target_record: TokenRecord | None = None
            for h, rec in self._tokens.items():
                if rec.token_id == token_id:
                    target_hash = h
                    target_record = rec
                    break

            if target_hash is None or target_record is None:
                return False

            now_ts = time.time()
            now_iso = datetime.now(timezone.utc).isoformat()

            # Determine if client recently held/invoked HID controls (< 30s)
            had_recent_hid = False
            has_hid_scope = any(s in {"mouse", "keyboard", "touch"} for s in target_record.scopes)
            if has_hid_scope and (now_ts - target_record.last_hid_call_ts <= 30.0):
                had_recent_hid = True

            tombstone = TombstoneRecord(
                token_hash=target_record.token_hash,
                token_id=target_record.token_id,
                token_prefix=target_record.token_prefix,
                kind=target_record.kind,
                label=target_record.label,
                client_id=target_record.client_id,
                scopes=target_record.scopes,
                revoked_at=now_iso,
                revoked_ts=now_ts,
            )

            del self._tokens[target_hash]
            self._tombstones[target_hash] = tombstone
            await self._flush_storage()

        self.audit.publish(
            severity="warn",
            category="TOKEN_REVOKED",
            message=f"Token revoked: {token_id}",
            token_id=token_id,
            client_label=target_record.label,
            detail={
                "token_id": token_id,
                "client_id": target_record.client_id,
                "had_recent_hid": had_recent_hid,
            },
        )
        return True

    async def revoke_all(self) -> int:
        """Revoke all active tokens."""
        async with self._lock:
            token_ids = [rec.token_id for rec in self._tokens.values()]

        count = 0
        for tid in token_ids:
            if await self.revoke_token(tid):
                count += 1
        return count

    async def revoke_by_raw_token(self, raw_token: str) -> bool:
        """RFC 7009 idempotent token revocation."""
        if not raw_token:
            return False
        token_hash = hashlib.sha256(raw_token.strip().encode("ascii")).hexdigest()
        tid = token_hash[:12]
        return await self.revoke_token(tid)

    # -------------------------------------------------------------------------
    # Crockford Base32 One-Time Approval Codes (XXXX-XXXX-XXXX)
    # -------------------------------------------------------------------------

    def mint_approval_code(
        self,
        scopes: Iterable[str],
        ttl_sec: int | None = None,
        label: str = "",
    ) -> str:
        """Mint a 12-char Crockford Base32 approval code (60-bit entropy)."""
        valid_scopes = validate_scopes(expand_scopes(scopes))
        effective_ttl = ttl_sec or self.config.approval_code_ttl_sec
        raw_code = "".join(secrets.choice(CROCKFORD_ALPHABET) for _ in range(12))
        formatted = format_crockford_code(raw_code)

        # Stored only as HMAC using boot secret
        code_hmac = hmac.new(
            self._boot_secret, raw_code.encode("ascii"), hashlib.sha256
        ).hexdigest()
        now = time.time()

        record = ApprovalCodeRecord(
            code_hmac=code_hmac,
            scopes=valid_scopes,
            ttl_sec=effective_ttl,
            label=label,
            created_at=now,
            expires_at=now + effective_ttl,
        )
        self._approval_codes[code_hmac] = record
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._flush_storage())
        except RuntimeError:
            pass
        return formatted

    def redeem_approval_code_scopes(
        self,
        raw_code: str,
        remote_ip: str,
    ) -> tuple[tuple[str, ...], int, str]:
        """Redeem a Crockford code returning its scopes, ttl_sec, and label."""
        self._rate_limiter.check_limit(remote_ip, max_failures=5)
        try:
            normalized = normalize_crockford_code(raw_code)
        except ValidationError:
            self._handle_code_failure(remote_ip)
            raise UnauthorizedError(reason="invalid_code")

        code_hmac = hmac.new(
            self._boot_secret, normalized.encode("ascii"), hashlib.sha256
        ).hexdigest()

        record = self._approval_codes.pop(code_hmac, None)
        now = time.time()
        if record is None or now >= record.expires_at:
            self._handle_code_failure(remote_ip)
            raise UnauthorizedError(reason="invalid_code")

        return record.scopes, record.ttl_sec, record.label

    async def redeem_approval_code(
        self,
        raw_code: str,
        remote_ip: str,
        client_name: str = "",
    ) -> str:
        """Redeem a Crockford code, enforcing per-IP rate limits and atomic single-use pop."""
        scopes, ttl_sec, code_label = self.redeem_approval_code_scopes(raw_code, remote_ip)

        raw_token = f"{OAT_PREFIX}{secrets.token_urlsafe(32)}"
        token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        token_id = token_hash[:12]
        token_prefix = raw_token[:18] + "..."
        now = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        expires_at = (now + ttl_sec) if ttl_sec > 0 else 0.0

        token_rec = TokenRecord(
            token_hash=token_hash,
            token_id=token_id,
            token_prefix=token_prefix,
            kind="oauth",
            label=code_label or client_name or "Approved Agent",
            client_id=client_name or "approval-code",
            scopes=scopes,
            created_at=now_iso,
            expires_at=expires_at,
            last_ip=remote_ip,
        )

        async with self._lock:
            self._tokens[token_hash] = token_rec
            await self._flush_storage()

        self.audit.publish(
            severity="info",
            category="CODE_REDEEMED",
            message=f"One-Time Approval Code redeemed by {remote_ip}",
            token_id=token_id,
            client_label=token_rec.label,
            remote_ip=remote_ip,
            detail={"token_id": token_id, "scopes": list(scopes)},
        )
        return raw_token

    def _handle_code_failure(self, remote_ip: str) -> None:
        """Record code verification failure and trigger defensive global burn if exceeded."""
        self._rate_limiter.record_failure(remote_ip)
        self._global_failed_code_attempts += 1
        if self._global_failed_code_attempts >= 20:
            self._approval_codes.clear()
            self.audit.publish(
                severity="critical",
                category="SECURITY_ALERT",
                message="Global approval codes burned due to excessive failed attempts",
                remote_ip=remote_ip,
            )

    # -------------------------------------------------------------------------
    # OAuth 2.1 Dynamic Client Registration (DCR) & PKCE S256
    # -------------------------------------------------------------------------

    def register_client(self, client_name: str, redirect_uris: list[str]) -> ClientRecord:
        """Register OAuth client enforcing safe redirect URI invariants (bounded 128 LRU)."""
        clean_name = client_name.strip()
        if not clean_name:
            raise ValidationError("client_name", "client_name cannot be empty")

        if not redirect_uris:
            raise ValidationError("redirect_uris", "redirect_uris cannot be empty")

        validated_uris: list[str] = []
        for uri in redirect_uris:
            self._validate_redirect_uri(uri)
            validated_uris.append(uri)

        client_id = f"client_{secrets.token_hex(12)}"
        now_iso = datetime.now(timezone.utc).isoformat()
        client = ClientRecord(
            client_id=client_id,
            client_name=clean_name,
            redirect_uris=tuple(validated_uris),
            created_at=now_iso,
        )

        if client_id in self._clients:
            self._clients.move_to_end(client_id)
        self._clients[client_id] = client

        # Evict oldest entry if exceeding 128 clients
        while len(self._clients) > 128:
            self._clients.popitem(last=False)

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._flush_storage())
        except RuntimeError:
            pass

        return client

    def _validate_redirect_uri(self, uri: str) -> None:
        """Validate redirect URI: loopback, https, or custom scheme (no dangerous schemes)."""
        parsed = urlparse(uri)
        scheme = parsed.scheme.lower()

        # Reject dangerous schemes outright
        if scheme in {"javascript", "data", "file", "blob", "vbscript", "about"}:
            raise ValidationError("redirect_uris", f"Dangerous scheme '{scheme}' forbidden")

        if parsed.fragment:
            raise ValidationError("redirect_uris", "Redirect URIs must not contain fragments")

        if "@" in parsed.netloc:
            raise ValidationError("redirect_uris", "Userinfo (@) in redirect URI forbidden")

        if scheme == "http":
            hostname = parsed.hostname or ""
            if hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValidationError(
                    "redirect_uris",
                    f"HTTP redirect URIs must be loopback only, got '{hostname}'",
                )
        elif scheme == "https":
            if "*" in parsed.netloc:
                raise ValidationError(
                    "redirect_uris", "Wildcard domains forbidden in redirect URIs"
                )
        else:
            # Custom app URI scheme (e.g. vscode:// or myapp://)
            if not re.match(r"^[a-z][a-z0-9+.-]*$", scheme):
                raise ValidationError("redirect_uris", f"Invalid URI scheme: '{scheme}'")

    def create_oauth_request(
        self,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        code_challenge_method: str,
        scopes: Iterable[str],
        state: str = "",
        remote_ip: str = "",
    ) -> OAuthRequestRecord:
        """Create OAuth 2.1 authorization request with mandatory PKCE S256."""
        if code_challenge_method != "S256":
            raise ValidationError(
                "code_challenge_method",
                "Only S256 PKCE is permitted; plain is forbidden",
            )

        if not PKCE_CHALLENGE_RE.match(code_challenge):
            raise ValidationError(
                "code_challenge",
                "code_challenge must be 43 base64url characters",
            )

        self._validate_redirect_uri(redirect_uri)
        parsed_redir = urlparse(redirect_uri)
        is_loopback_http = parsed_redir.scheme.lower() == "http"

        client = self._clients.get(client_id)
        if client is None:
            if client_id.strip() and is_loopback_http:
                now_iso = datetime.now(timezone.utc).isoformat()
                client = ClientRecord(
                    client_id=client_id.strip(),
                    client_name=client_id.strip(),
                    redirect_uris=(redirect_uri,),
                    created_at=now_iso,
                )
                self._clients[client.client_id] = client
            else:
                raise ValidationError("client_id", f"Unknown client_id: '{client_id}'")

        if redirect_uri not in client.redirect_uris:
            if is_loopback_http:
                client = ClientRecord(
                    client_id=client.client_id,
                    client_name=client.client_name,
                    redirect_uris=(*client.redirect_uris, redirect_uri),
                    created_at=client.created_at,
                )
                self._clients[client.client_id] = client
            else:
                raise ValidationError(
                    "redirect_uri", f"Unregistered redirect_uri: '{redirect_uri}'"
                )

        valid_scopes = validate_scopes(expand_scopes(scopes))
        req_id = secrets.token_urlsafe(16)
        user_code = f"PIKVM-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        poll_token = secrets.token_urlsafe(24)
        now = time.time()
        record = OAuthRequestRecord(
            req_id=req_id,
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            requested_scopes=valid_scopes,
            state=state,
            expires_at=now + 300.0,
            client_name=client.client_name,
            user_code=user_code,
            poll_token=poll_token,
            status="pending",
            created_at=now,
            remote_ip=remote_ip or "OAuth 2.0 PKCE",
        )
        self._oauth_requests[req_id] = record
        return record

    def get_oauth_request(self, req_id: str) -> OAuthRequestRecord | None:
        """Get OAuth request if not expired."""
        req = self._oauth_requests.get(req_id)
        if req is not None and time.time() < req.expires_at:
            return req
        return None

    def get_client(self, client_id: str) -> ClientRecord | None:
        """Get registered OAuth client."""
        return self._clients.get(client_id)

    def approve_oauth_request(
        self,
        req_id: str,
        approved_scopes: Iterable[str],
        ttl_sec: int | None = None,
    ) -> str:
        """Approve OAuth request and issue single-use authorization code (TTL <= 120s)."""
        now = time.time()
        req = self._oauth_requests.get(req_id)
        if req is None or now >= req.expires_at:
            raise UnauthorizedError(reason="invalid_request")

        if req.status == "approved" and req.auth_code:
            return req.auth_code

        if req.status != "pending":
            raise UnauthorizedError(reason="invalid_request")

        # Admin selection overrides / bounds requested scopes
        valid_approved = validate_scopes(expand_scopes(approved_scopes))
        auth_code = f"code_{secrets.token_urlsafe(32)}"
        record = AuthCodeRecord(
            code=auth_code,
            client_id=req.client_id,
            redirect_uri=req.redirect_uri,
            code_challenge=req.code_challenge,
            scopes=valid_approved,
            ttl_sec=ttl_sec or self.config.default_token_ttl_sec,
            expires_at=now + 120.0,
        )
        self._auth_codes[auth_code] = record
        req.status = "approved"
        req.auth_code = auth_code
        params: dict[str, str] = {"code": auth_code}
        if req.state:
            params["state"] = req.state
        req.redirect_url = _append_query_params(req.redirect_uri, params)
        return auth_code

    def deny_oauth_request(self, req_id: str) -> bool:
        """Deny/reject a pending OAuth authorization request (Dash parity)."""
        now = time.time()
        req = self._oauth_requests.get(req_id)
        if req is None or now >= req.expires_at or req.status != "pending":
            return False

        req.status = "denied"
        params: dict[str, str] = {
            "error": "access_denied",
            "error_description": "The connection request was disapproved by the administrator.",
        }
        if req.state:
            params["state"] = req.state
        req.redirect_url = _append_query_params(req.redirect_uri, params)
        return True

    def pop_last_refresh_token(self, access_token: str) -> str:
        """Retrieve and clear the newly minted refresh token for an access token."""
        return self._last_issued_refresh_tokens.pop(access_token, "")

    async def exchange_oauth_code(
        self,
        code: str,
        code_verifier: str,
        client_id: str,
        redirect_uri: str,
    ) -> str:
        """Exchange authorization code for oat token, burning code on first attempt."""
        # 1. Atomically delete code on FIRST attempt to prevent brute force
        record = self._auth_codes.pop(code, None)
        now = time.time()
        if record is None or now >= record.expires_at:
            raise UnauthorizedError(reason="invalid_grant")

        # 2. Verify client and redirect_uri match (allow empty redirect_uri if unambiguous)
        if client_id and record.client_id != client_id:
            raise UnauthorizedError(reason="invalid_grant")
        if redirect_uri and record.redirect_uri != redirect_uri:
            raise UnauthorizedError(reason="invalid_grant")

        # 3. Validate code_verifier format
        if not PKCE_VERIFIER_RE.match(code_verifier):
            raise UnauthorizedError(reason="invalid_grant")

        # 4. Verify PKCE S256 challenge in constant time
        verifier_hash = hashlib.sha256(code_verifier.encode("ascii")).digest()
        computed_challenge = base64.urlsafe_b64encode(verifier_hash).decode("ascii").rstrip("=")

        if not hmac.compare_digest(computed_challenge, record.code_challenge):
            raise UnauthorizedError(reason="invalid_grant")

        # 5. Mint scoped oat token and refresh token
        raw_token = f"{OAT_PREFIX}{secrets.token_urlsafe(32)}"
        token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        token_id = token_hash[:12]
        token_prefix = raw_token[:18] + "..."

        raw_refresh = f"{RT_PREFIX}{secrets.token_urlsafe(32)}"
        refresh_hash = hashlib.sha256(raw_refresh.encode("ascii")).hexdigest()

        now_iso = datetime.now(timezone.utc).isoformat()
        expires_at = (now + record.ttl_sec) if record.ttl_sec > 0 else 0.0

        client_rec = self._clients.get(record.client_id)
        label = client_rec.client_name if client_rec else record.client_id

        token_rec = TokenRecord(
            token_hash=token_hash,
            token_id=token_id,
            token_prefix=token_prefix,
            kind="oauth",
            label=label,
            client_id=record.client_id,
            scopes=record.scopes,
            created_at=now_iso,
            expires_at=expires_at,
            refresh_token_hash=refresh_hash,
        )

        async with self._lock:
            self._tokens[token_hash] = token_rec
            self._last_issued_refresh_tokens[raw_token] = raw_refresh
            await self._flush_storage()

        self.audit.publish(
            severity="info",
            category="OAUTH_TOKEN_ISSUED",
            message=f"OAuth token issued to client {record.client_id}",
            token_id=token_id,
            client_label=label,
            detail={"token_id": token_id, "scopes": list(record.scopes)},
        )
        return raw_token

    async def rotate_refresh_token(
        self,
        raw_refresh_token: str,
        ttl_sec: int | None = None,
    ) -> tuple[str, str, TokenRecord]:
        """Rotate an active refresh token, issuing a new access_token and refresh_token."""
        clean_rt = raw_refresh_token.strip()
        if not clean_rt or not clean_rt.startswith(RT_PREFIX):
            raise UnauthorizedError(reason="invalid_grant")

        rt_hash = hashlib.sha256(clean_rt.encode("ascii")).hexdigest()
        now = time.time()
        effective_ttl = ttl_sec if ttl_sec is not None else self.config.default_token_ttl_sec

        async with self._lock:
            old_hash: str | None = None
            old_rec: TokenRecord | None = None
            for h, rec in self._tokens.items():
                if rec.refresh_token_hash and hmac.compare_digest(rec.refresh_token_hash, rt_hash):
                    old_hash = h
                    old_rec = rec
                    break

            if old_hash is None or old_rec is None:
                raise UnauthorizedError(reason="invalid_grant")

            # Remove old token record and mint rotated token + refresh token
            del self._tokens[old_hash]

            new_token = f"{OAT_PREFIX}{secrets.token_urlsafe(32)}"
            new_hash = hashlib.sha256(new_token.encode("ascii")).hexdigest()
            new_id = new_hash[:12]
            new_prefix = new_token[:18] + "..."

            new_refresh = f"{RT_PREFIX}{secrets.token_urlsafe(32)}"
            new_rt_hash = hashlib.sha256(new_refresh.encode("ascii")).hexdigest()

            now_iso = datetime.now(timezone.utc).isoformat()
            expires_at = (now + effective_ttl) if effective_ttl > 0 else 0.0

            new_rec = TokenRecord(
                token_hash=new_hash,
                token_id=new_id,
                token_prefix=new_prefix,
                kind="oauth",
                label=old_rec.label,
                client_id=old_rec.client_id,
                scopes=old_rec.scopes,
                created_at=now_iso,
                expires_at=expires_at,
                last_seen_at=now_iso,
                last_ip=old_rec.last_ip,
                call_count=old_rec.call_count,
                denied_count=old_rec.denied_count,
                refresh_token_hash=new_rt_hash,
            )
            self._tokens[new_hash] = new_rec
            await self._flush_storage()

        self.audit.publish(
            severity="info",
            category="OAUTH_TOKEN_REFRESHED",
            message=f"OAuth token refreshed for client {new_rec.client_id}",
            token_id=new_rec.token_id,
            client_label=new_rec.label,
            detail={"token_id": new_rec.token_id, "scopes": list(new_rec.scopes)},
        )
        return new_token, new_refresh, new_rec

    # -------------------------------------------------------------------------
    # Pending Device / Agent-Initiated Requests
    # -------------------------------------------------------------------------

    def create_pending_request(
        self,
        client_name: str,
        requested_scopes: Iterable[str],
        note: str = "",
        remote_ip: str = "",
    ) -> tuple[str, str]:
        """Create an agent-initiated pending approval request (bounded max 32)."""
        valid_scopes = validate_scopes(expand_scopes(requested_scopes))
        pending_id = secrets.token_hex(8)
        poll_token = secrets.token_urlsafe(24)
        now = time.time()

        req = PendingDeviceRequest(
            pending_id=pending_id,
            poll_token=poll_token,
            client_name=client_name or "Agent Device",
            requested_scopes=valid_scopes,
            note=note,
            remote_ip=remote_ip,
            created_at=now,
            expires_at=now + 300.0,
        )

        if pending_id in self._pending_requests:
            self._pending_requests.move_to_end(pending_id)
        self._pending_requests[pending_id] = req

        # Evict oldest if exceeding 32 pending requests
        while len(self._pending_requests) > 32:
            self._pending_requests.popitem(last=False)

        return pending_id, poll_token

    async def approve_pending_request(
        self,
        pending_id: str,
        scopes: Iterable[str],
        ttl_sec: int = 86400,
    ) -> bool:
        """Approve pending request and mint token awaiting poll retrieval."""
        req = self._pending_requests.get(pending_id)
        now = time.time()
        if req is None or now >= req.expires_at or req.status != "pending":
            return False

        valid_scopes = validate_scopes(expand_scopes(scopes))
        raw_token = f"{OAT_PREFIX}{secrets.token_urlsafe(32)}"
        token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        token_id = token_hash[:12]
        token_prefix = raw_token[:18] + "..."
        now_iso = datetime.now(timezone.utc).isoformat()
        expires_at = (now + ttl_sec) if ttl_sec > 0 else 0.0

        token_rec = TokenRecord(
            token_hash=token_hash,
            token_id=token_id,
            token_prefix=token_prefix,
            kind="oauth",
            label=req.client_name,
            client_id=req.client_name,
            scopes=valid_scopes,
            created_at=now_iso,
            expires_at=expires_at,
            last_ip=req.remote_ip,
        )

        async with self._lock:
            self._tokens[token_hash] = token_rec
            await self._flush_storage()

        req.status = "approved"
        req.issued_token = raw_token
        req.approved_scopes = valid_scopes
        return True

    def poll_pending_request(self, pending_id: str, poll_token: str) -> dict[str, Any]:
        """Poll pending request status and retrieve issued token once approved."""
        req = self._pending_requests.get(pending_id)
        now = time.time()
        if req is None or now >= req.expires_at:
            raise UnauthorizedError(reason="invalid_request")

        if not hmac.compare_digest(req.poll_token, poll_token):
            raise UnauthorizedError(reason="invalid_request")

        if req.status == "pending":
            return {"status": "pending"}

        if req.status == "approved" and req.issued_token:
            token = req.issued_token
            # Burn pending request
            del self._pending_requests[pending_id]
            return {
                "status": "approved",
                "token": token,
                "scopes": list(req.approved_scopes),
            }

        raise UnauthorizedError(reason="invalid_request")

    # -------------------------------------------------------------------------
    # Maintenance & Queries
    # -------------------------------------------------------------------------

    async def sweep_expired(self) -> None:
        """Sweep expired tokens, 24h tombstones, and transient codes."""
        now = time.time()
        cutoff_24h = now - 86400.0

        async with self._lock:
            # Sweep tokens
            expired_hashes = [
                h for h, t in self._tokens.items() if t.expires_at > 0.0 and now >= t.expires_at
            ]
            for h in expired_hashes:
                del self._tokens[h]

            # Sweep tombstones older than 24h
            old_tombstones = [
                h for h, t in self._tombstones.items() if t.revoked_ts < cutoff_24h
            ]
            for h in old_tombstones:
                del self._tombstones[h]

            # Sweep approval codes
            expired_codes = [
                k for k, c in self._approval_codes.items() if now >= c.expires_at
            ]
            for k in expired_codes:
                del self._approval_codes[k]

            if expired_hashes or old_tombstones:
                await self._flush_storage()

    def get_token_summaries(self) -> list[dict[str, Any]]:
        """Return public non-sensitive summaries of active tokens."""
        return [
            {
                "token_id": t.token_id,
                "token_prefix": t.token_prefix,
                "kind": t.kind,
                "label": t.label,
                "client_id": t.client_id,
                "scopes": list(t.scopes),
                "created_at": t.created_at,
                "expires_at": t.expires_at,
                "last_seen_at": t.last_seen_at,
                "last_ip": t.last_ip,
                "active_tool": t.active_tool,
                "call_count": t.call_count,
            }
            for t in self._tokens.values()
        ]
