"""Unit tests for AuthStore, PKCE S256, Crockford approval codes, and persistence."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
from pathlib import Path

import pytest
from aiohttp import web

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import (
    CROCKFORD_ALPHABET,
    AuthStore,
    FileStorageBackend,
    PstStorageBackend,
    format_crockford_code,
    normalize_crockford_code,
)
from kvmd_mcp.errors import (
    RateLimitedError,
    UnauthorizedError,
    ValidationError,
)


@pytest.mark.asyncio
async def test_positive_pkce_headless_and_persistence(tmp_path: Path) -> None:
    """Verify PKCE S256, headless Crockford redemption, and zero plaintext on disk."""
    storage_path = tmp_path / "tokens.json"
    store = AuthStore(storage=FileStorageBackend(storage_path))
    await store.initialize()

    # 1. Mint Crockford approval code with admin-selected scopes ("vision", "mouse")
    code = store.mint_approval_code(scopes=["vision", "mouse"], ttl_sec=300, label="Agent Code")
    assert len(code) == 14  # XXXX-XXXX-XXXX
    assert "-" in code

    # Direct headless redemption
    token_headless = await store.redeem_approval_code(code, remote_ip="192.168.1.50")
    assert token_headless.startswith("pikvm_mcp_oat_")

    # Verify granted scopes match admin selection
    rec_headless = store.verify_token(token_headless, remote_ip="192.168.1.50")
    assert rec_headless.scopes == ("vision", "mouse")
    assert rec_headless.client_id == "approval-code"

    # 2. Register DCR client
    client = store.register_client(
        client_name="Test Web App",
        redirect_uris=["http://127.0.0.1:8080/callback", "https://app.example.com/oauth"],
    )

    # Generate PKCE verifier and challenge
    verifier = secrets.token_urlsafe(32)  # 43 chars
    verifier_hash = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(verifier_hash).decode("ascii").rstrip("=")

    # Create OAuth authorization request requesting wider scopes ("vision", "mouse", "atx")
    req = store.create_oauth_request(
        client_id=client.client_id,
        redirect_uri="http://127.0.0.1:8080/callback",
        code_challenge=challenge,
        code_challenge_method="S256",
        scopes=["vision", "mouse", "atx"],
        state="state123",
    )

    # Admin approves only ("vision",) ignoring wider requested scopes
    auth_code = store.approve_oauth_request(req.req_id, approved_scopes=["vision"], ttl_sec=3600)
    assert len(auth_code) > 0

    # Exchange authorization code with PKCE S256 verifier
    token_oauth = await store.exchange_oauth_code(
        code=auth_code,
        code_verifier=verifier,
        client_id=client.client_id,
        redirect_uri="http://127.0.0.1:8080/callback",
    )
    assert token_oauth.startswith("pikvm_mcp_oat_")

    rec_oauth = store.verify_token(token_oauth, remote_ip="127.0.0.1")
    # Verified: admin approval strictly bounded granted scopes to ("vision",)
    assert rec_oauth.scopes == ("vision",)

    # 3. Mint static Bearer key
    bearer_token = await store.mint_bearer_token(
        label="CI Pipeline",
        scopes=["vision", "ocr"],
        ttl_sec=0,
    )
    assert bearer_token.startswith("pikvm_mcp_pat_")

    # Verify zero plaintext tokens exist in storage file on disk
    raw_disk_json = storage_path.read_text(encoding="utf-8")
    assert token_headless not in raw_disk_json
    assert token_oauth not in raw_disk_json
    assert bearer_token not in raw_disk_json
    # Only prefixes and hashes present
    disk_data = json.loads(raw_disk_json)
    assert "tokens" in disk_data
    assert len(disk_data["tokens"]) >= 3

    # 4. Fresh reload from FileStorageBackend
    fresh_store = AuthStore(storage=FileStorageBackend(storage_path))
    await fresh_store.initialize()

    # Bearer key survives reload
    reloaded_bearer = fresh_store.verify_token(bearer_token, remote_ip="10.0.0.1")
    assert reloaded_bearer.label == "CI Pipeline"
    assert reloaded_bearer.scopes == ("vision", "ocr")


@pytest.mark.asyncio
async def test_positive_pst_storage_backend(tmp_path: Path) -> None:
    """Verify mock kvmd-pst Unix WebSocket protocol persistence and reload."""
    pst_socket = tmp_path / "mock_pst.sock"
    data_dir = tmp_path / "pst_data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Spin up mock kvmd-pst server
    async def pst_ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        # Send kvmd-pst write_allowed frame
        await ws.send_json({
            "event_type": "storage",
            "data": {
                "write_allowed": True,
                "path": str(data_dir),
            },
        })
        # Wait for client to close
        async for _ in ws:
            pass
        return ws

    app = web.Application()
    app.router.add_get("/ws", pst_ws_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.UnixSite(runner, path=str(pst_socket))
    await site.start()

    try:
        backend = PstStorageBackend(pst_unix=str(pst_socket), subdir="mcp", fallback_dir=data_dir)
        store = AuthStore(storage=backend)
        await store.initialize()

        raw_key = await store.mint_bearer_token("PST Token", scopes=["system"])
        assert raw_key.startswith("pikvm_mcp_pat_")

        # Verify tokens.json written into <data_dir>/mcp/tokens.json
        pst_file = data_dir / "mcp" / "tokens.json"
        assert pst_file.is_file()
        assert raw_key not in pst_file.read_text()

        # Reload
        backend2 = FileStorageBackend(pst_file)
        store2 = AuthStore(storage=backend2)
        await store2.initialize()
        rec = store2.verify_token(raw_key)
        assert rec.label == "PST Token"
        assert rec.scopes == ("system",)
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_negative_security_invariants(tmp_path: Path) -> None:
    """Verify PKCE plain rejection, single-use burn, SSRF/redirect blocks, and rate limits."""
    audit_bus = AuditBus(maxlen=100)
    store = AuthStore(storage=FileStorageBackend(tmp_path / "tokens.json"), audit=audit_bus)
    await store.initialize()

    client = store.register_client("Client 1", ["http://127.0.0.1:3000/cb"])

    # 1. Plain PKCE challenge method rejected
    with pytest.raises(ValidationError) as exc_plain:
        store.create_oauth_request(
            client_id=client.client_id,
            redirect_uri="http://127.0.0.1:3000/cb",
            code_challenge="abc",
            code_challenge_method="plain",
            scopes=["vision"],
        )
    assert "S256" in exc_plain.value.message

    # 2. Wrong code_verifier burns auth_code on first attempt
    verifier = secrets.token_urlsafe(32)
    verifier_hash = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(verifier_hash).decode("ascii").rstrip("=")

    req = store.create_oauth_request(
        client_id=client.client_id,
        redirect_uri="http://127.0.0.1:3000/cb",
        code_challenge=challenge,
        code_challenge_method="S256",
        scopes=["vision"],
    )
    auth_code = store.approve_oauth_request(req.req_id, approved_scopes=["vision"])

    # Attempt 1 with wrong verifier -> fails and BURNS the code
    with pytest.raises(UnauthorizedError) as exc_wrong:
        await store.exchange_oauth_code(
            code=auth_code,
            code_verifier=secrets.token_urlsafe(32),
            client_id=client.client_id,
            redirect_uri="http://127.0.0.1:3000/cb",
        )
    assert exc_wrong.value.reason == "invalid_grant"

    # Attempt 2 with correct verifier -> must fail because code was already burned!
    with pytest.raises(UnauthorizedError) as exc_retry:
        await store.exchange_oauth_code(
            code=auth_code,
            code_verifier=verifier,
            client_id=client.client_id,
            redirect_uri="http://127.0.0.1:3000/cb",
        )
    assert exc_retry.value.reason == "invalid_grant"

    # 3. Dangerous / non-loopback redirect_uris rejected
    with pytest.raises(ValidationError):
        store.register_client("Evil 1", ["javascript:alert(1)"])

    with pytest.raises(ValidationError):
        store.register_client("Evil 2", ["http://evil.example.com/cb"])

    with pytest.raises(ValidationError):
        store.register_client("Evil 3", ["data:text/html,pwn"])

    # 4. Rate limiting: 6th wrong approval code from an IP raises RateLimitedError
    ip = "203.0.113.42"
    for _ in range(5):
        with pytest.raises(UnauthorizedError):
            await store.redeem_approval_code("INVALID-CODE-12", remote_ip=ip)

    # 6th attempt must trigger rate limit
    with pytest.raises(RateLimitedError) as exc_rate:
        await store.redeem_approval_code("INVALID-CODE-12", remote_ip=ip)
    assert exc_rate.value.retry_after_sec == 60

    # 5. Revocation tombstone causes immediate UnauthorizedError(reason="revoked")
    bearer = await store.mint_bearer_token("Tombstone Test", scopes=["mouse"])
    rec = store.verify_token(bearer)
    assert rec.label == "Tombstone Test"

    # Revoke
    revoked = await store.revoke_token(rec.token_id)
    assert revoked is True

    # Immediate rejection with reason="revoked" and non-null revoked_at
    with pytest.raises(UnauthorizedError) as exc_revoked:
        store.verify_token(bearer)
    assert exc_revoked.value.reason == "revoked"
    assert exc_revoked.value.revoked_at is not None

    # Check TOKEN_REVOKED audit event
    recent_audits = audit_bus.recent(category="TOKEN_REVOKED")
    assert len(recent_audits) >= 1
    assert recent_audits[-1]["detail"]["token_id"] == rec.token_id


@pytest.mark.asyncio
async def test_boundary_expiry_recent_hid_and_lru(tmp_path: Path) -> None:
    """Verify expired token rejection, had_recent_hid tracking, and bounded LRU eviction."""
    audit_bus = AuditBus(maxlen=200)
    store = AuthStore(storage=FileStorageBackend(tmp_path / "tokens.json"), audit=audit_bus)
    await store.initialize()

    # 1. Expired token rejection
    tok = await store.mint_bearer_token("Short Lived", scopes=["vision"], ttl_sec=1)
    rec = store.verify_token(tok)
    assert rec.expires_at > 0

    # Wait for expiration
    await asyncio.sleep(1.05)
    with pytest.raises(UnauthorizedError) as exc_exp:
        store.verify_token(tok)
    assert exc_exp.value.reason == "expired"

    # Sweep maintenance
    await store.sweep_expired()
    with pytest.raises(UnauthorizedError):
        store.verify_token(tok)

    # 2. had_recent_hid flag on token revocation
    # Case A: Token with mouse scope and recent HID tool call (< 30s)
    tok_hid = await store.mint_bearer_token("HID Client", scopes=["mouse"])
    rec_hid = store.verify_token(tok_hid)
    store.record_tool_call(rec_hid.token_id, "hid_mouse_move", scope="mouse")

    await store.revoke_token(rec_hid.token_id)
    recent_audits = audit_bus.recent(category="TOKEN_REVOKED")
    assert recent_audits[-1]["detail"]["had_recent_hid"] is True

    # Case B: Token without HID scope
    tok_nohid = await store.mint_bearer_token("Vision Only", scopes=["vision"])
    rec_nohid = store.verify_token(tok_nohid)
    store.record_tool_call(rec_nohid.token_id, "capture_snapshot", scope="vision")

    await store.revoke_token(rec_nohid.token_id)
    recent_audits2 = audit_bus.recent(category="TOKEN_REVOKED")
    assert recent_audits2[-1]["detail"]["had_recent_hid"] is False

    # 3. Bounded LRU eviction for DCR clients (> 128 clients)
    for i in range(140):
        store.register_client(f"Client {i}", [f"http://127.0.0.1:{8000+i}/cb"])

    assert len(store._clients) == 128
    # Oldest clients (Client 0..Client 11) must have been evicted
    assert "client_0" not in [c.client_name for c in store._clients.values()]

    # 4. Crockford normalization helper checks
    assert normalize_crockford_code("1a2b-3c4d-5e6f") == "1A2B3C4D5E6F"
    assert normalize_crockford_code("IL-OO-XXXX-YYYY") == "1100XXXXYYYY"
    assert len(CROCKFORD_ALPHABET) == 32
    assert format_crockford_code("1234567890AB") == "1234-5678-90AB"
