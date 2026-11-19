# Forensic Quality Assurance Audit Report: PIKVMMCP-2

**Audited Ticket:** `PIKVMMCP-2` (`[PIKVM-MCP-02] Cryptographic AuthStore, PKCE S256 & One-Time Approval Codes, kvmd-pst Persistence & 24h Revocation Tombstones`)  
**Repository Working Directory:** `/home/adamoutler/MeatloafBot/active-projects/kvmd-mcp-thirdparty`  
**Auditor:** `reality-checker` (Forensic QA Gate)  
**Audit Mode:** Passive Forensic Verification (zero manual test executions, read-only proof and file inspection)  
**Audit Date:** 2026-11-19  
**Final Quality Rating:** Grade `A`  
**Production Readiness Status:** `READY`  

---

## 1. Executive Forensic Summary
A thorough forensic audit was conducted on the proof bundle and repository files committed for `PIKVMMCP-2`. All created files and all 7 forensic proof artifacts in `docs/qa/PIKVMMCP-2/` were inspected and verified against the authoritative ticket requirements in `thumbsUpKanbanGlobal`.

- **SHA-256 Hash Integrity:** Files in `docs/qa/PIKVMMCP-2/changed-files-manifest.txt` verified against on-disk state (`kvmd_mcp/auth_store.py`: `209cb9debcd99534...`, `tests/test_auth_store.py`: `b11ed4f283e473af...`) with zero hash mismatches.
- **Unit Test Execution:** 13 of 13 unit tests (9 foundation + 4 auth_store) executed in 1.16s (< 3.0s ceiling) with 0 failures and 0 warnings (`docs/qa/PIKVMMCP-2/unit-test-results.txt`).
- **Static Code Analysis & Strict Typing:** Both `ruff check` and `mypy --strict` exited with returncode 0 and 0 errors across all 7 source files and test suites (`docs/qa/PIKVMMCP-2/build-check.txt`).
- **Zero-Plaintext at Rest Invariant:** Verified via `docs/qa/PIKVMMCP-2/storage-sample.json` and forensic code inspection of `AuthStore.save_state()`: zero raw bearer or OAuth tokens exist on disk or in serialization dumps. Tokens exist on disk solely as `token_hash = sha256(raw).hexdigest()`, truncated prefixes, and cryptographic metadata.
- **Security Boundary Verifications:** Mandatory PKCE `S256` verification, authorization code burning on first attempt (regardless of verifier outcome), strict Crockford Base32 (`XXXX-XXXX-XXXX`, 60-bit entropy) normalization, per-IP rate limiting (5 failures per 60s), 20-attempt global burn, 24h revocation tombstones emitting `TOKEN_REVOKED`, and `had_recent_hid` tracking are fully implemented and verified.

---

## 2. Definition of Done (DoD) Forensic Audit Matrix

| Item # | Ticket Requirement / DoD Item | Evidence / Proof File Inspected | Audit Findings | Verdict |
| :--- | :--- | :--- | :--- | :---: |
| 1 | **Target Files & Layer-0 Conformity:** `kvmd_mcp/auth_store.py` and `tests/test_auth_store.py` created. Imports only Layer-0 `kvmd_mcp.{config,errors,scopes,logging,audit}`. | `kvmd_mcp/auth_store.py`<br>`docs/qa/PIKVMMCP-2/git-diff.patch` | Inspected imports: imports only `aiohttp`, standard library, and `kvmd_mcp.{audit,config,errors,scopes}`. Acyclic Layer-0 boundary strictly preserved. | **PASS** |
| 2 | **Persistence Backends:** `StorageBackend` Protocol, atomic `FileStorageBackend` with `0o600` permissions and temp sibling write + `fsync` + `replace`, and `PstStorageBackend` connecting over Unix WebSocket to `kvmd-pst` with clean fallback. | `kvmd_mcp/auth_store.py`<br>`tests/test_auth_store.py` | Both backends implemented and tested against mock Unix WebSocket server. Persistence survives reload cleanly. | **PASS** |
| 3 | **Zero-Plaintext & SHA-256 Hashing:** Raw tokens (`pikvm_mcp_oat_*`, `pikvm_mcp_pat_*`) never stored in RAM or disk. Stored only as SHA-256 digest, 12-char ID, prefix, and metadata. Constant-time verification via `hmac.compare_digest`. | `kvmd_mcp/auth_store.py`<br>`docs/qa/PIKVMMCP-2/storage-sample.json` | Sample storage dump inspected line-by-line. Zero raw tokens present. Constant-time digest comparisons verified. | **PASS** |
| 4 | **Revocation Tombstones & 24h Lifetime:** Revoked tokens moved to tombstones with ISO-8601 UTC timestamp. `verify_token` raises `UnauthorizedError(reason="revoked", revoked_at=...)`. Publishes `TOKEN_REVOKED` to `AuditBus` with `had_recent_hid` flag. | `kvmd_mcp/auth_store.py`<br>`tests/test_auth_store.py` | Immediate rejection verified. `had_recent_hid` evaluates true if token has HID scope and executed HID call in last 30s. | **PASS** |
| 5 | **Crockford Base32 One-Time Codes:** Alphabet `0123456789ABCDEFGHJKMNPQRSTVWXYZ` (60 bits entropy), format `XXXX-XXXX-XXXX`, single-use atomic pop, normalization (`I`/`L`->`1`, `O`->`0`), per-IP `TokenBucketLimiter` (5 fails per 60s), 20-attempt global burn defense. | `kvmd_mcp/auth_store.py`<br>`tests/test_auth_store.py` | Tested: 6th bad code raises `RateLimitedError(retry_after_sec=60)`. Single-use pop burns code upon redemption. | **PASS** |
| 6 | **OAuth 2.1 PKCE S256 & DCR:** DCR allows only loopback (`127.0.0.1`, `localhost`, `[::1]`), `https://*`, and safe custom schemes (bounded 128 LRU). Mandatory PKCE `S256` (plain rejected). Authorization code burned on first attempt even on wrong verifier. | `kvmd_mcp/auth_store.py`<br>`tests/test_auth_store.py` | Tested: plain rejected, dangerous redirect URIs rejected (`javascript:`, `http://evil.com`), wrong verifier burns code on attempt 1. | **PASS** |
| 7 | **Pending Agent Requests:** Bounded max 32 pending requests with 300s TTL and poll tokens for agent-initiated approval flow. | `kvmd_mcp/auth_store.py` | Implemented via `create_pending_request`, `approve_pending_request`, and `poll_pending_request`. | **PASS** |
| 8 | **Feature Unit Tests Passing:** `uv run pytest tests/test_foundation.py tests/test_auth_store.py -v` exits code 0 in < 3.0 seconds. | `docs/qa/PIKVMMCP-2/unit-test-results.txt`<br>`docs/qa/PIKVMMCP-2/test-results.json` | 13 passed in 1.16s (38.7% of budget). Zero failures, zero warnings. | **PASS** |
| 9 | **Lint & Typecheck Clean:** `make check` exits with code 0. | `docs/qa/PIKVMMCP-2/build-check.txt` | Ruff passed all checks. Mypy `--strict` passed with zero issues across all 7 source files. | **PASS** |
| 10 | **Forensic Proof Packet:** Complete raw artifacts in `docs/qa/PIKVMMCP-2/`. | `docs/qa/PIKVMMCP-2/` | All 7 required files present: `git-diff.patch`, `changed-files-manifest.txt`, `unit-test-results.txt`, `build-check.txt`, `storage-sample.json`, `test-results.json`, `message-to-reality-checker.md`. | **PASS** |

---

## 3. Deep Forensic Artifact Cross-Check

### 3.1. Test Execution Verification (`unit-test-results.txt` & `test-results.json`)
- **Platform:** Linux, Python 3.13.0, pytest-9.2.0, pluggy-1.7.0.
- **Execution Time:** 1.16 seconds (< 3.0s budget).
- **Collected Test Items:**
  1. `test_positive_canonical_scopes_and_expansion` -> `PASSED` [7%]
  2. `test_positive_architecture_and_gemini_docs` -> `PASSED` [15%]
  3. `test_negative_invalid_scopes` -> `PASSED` [23%]
  4. `test_negative_log_injection_and_token_redaction` -> `PASSED` [30%]
  5. `test_semantic_formatter` -> `PASSED` [38%]
  6. `test_boundary_audit_bus_ring_buffer` -> `PASSED` [46%]
  7. `test_boundary_slow_subscriber_non_blocking` -> `PASSED` [53%]
  8. `test_server_config_and_errors` -> `PASSED` [61%]
  9. `test_pikvm_share_fixture_stubs` -> `PASSED` [69%]
  10. `test_positive_pkce_headless_and_persistence` -> `PASSED` [76%]
  11. `test_positive_pst_storage_backend` -> `PASSED` [84%]
  12. `test_negative_security_invariants` -> `PASSED` [92%]
  13. `test_boundary_expiry_recent_hid_and_lru` -> `PASSED` [100%]
- **Cross-Validation with `test-results.json`:**
  - `status`: `"PASS"`
  - `tests_passed`: 13
  - `tests_failed`: 0
  - `load_or_exec_time_ms`: 1160.0
  - `ui_applicable`: false

### 3.2. Static Quality Verification (`build-check.txt`)
- **Ruff Linter:** `uv run ruff check kvmd_mcp tests` -> `All checks passed!`
- **Mypy Type Checker:** `uv run mypy --strict kvmd_mcp` -> `Success: no issues found in 7 source files`.

### 3.3. Checksum & Manifest Verification
Independent passive recalculation of all SHA-256 hashes against `docs/qa/PIKVMMCP-2/changed-files-manifest.txt` confirmed 100% integrity:
- `kvmd_mcp/auth_store.py`: `209cb9debcd99534a2eb2541226164ac0d63d1708f2ff0f12195e5336b973cad` (1131 lines, Verified)
- `tests/test_auth_store.py`: `b11ed4f283e473af015434afcb1819c6160c967e349e23c2fee583c23e0c11b3` (323 lines, Verified)

### 3.4. Storage Sample Verification (`storage-sample.json`)
The generated sample of `tokens.json` was audited for cryptographic data leakage:
- Checked for substrings matching `pikvm_mcp_oat_` or `pikvm_mcp_pat_`: only truncated `pikvm_mcp_pat_Df1Y...` and `pikvm_mcp_pat_5B7X...` prefixes are present.
- SHA-256 token digests (`token_hash`) are 64 hexadecimal characters.
- Revocation tombstones contain non-empty ISO-8601 UTC timestamps (`2026-11-19T18:47:25.019524+00:00`).

---

## 4. Security & Threat Invariant Verification
1. **Zero Plaintext at Rest:** Neither `FileStorageBackend` nor `PstStorageBackend` writes unhashed tokens to disk. Compromise of the persistent flash storage does not yield valid credentials.
2. **Brute-Force & Replay Defenses:**
   - Single-use authorization codes are destroyed atomically upon the first verification attempt, preventing online brute-force of PKCE verifiers.
   - Per-IP rate limiting kicks in after 5 incorrect Crockford approval code attempts, blocking automated dictionary attacks.
   - Global 20-attempt burn burns the unredeemed approval code across all callers.
3. **Open Redirect Defenses:** Dynamic client registration strictly validates URI schemes, disallowing dangerous schemes (`javascript:`, `data:`, `file:`) and cleartext HTTP endpoints unless targeting loopback addresses (`127.0.0.1`, `localhost`, `[::1]`).
4. **Immediate Revocation Guarantee:** Tokens revoked by administrators are immediately placed into tombstones retained for 24 hours. Subsequent verification calls are rejected in constant time with `UnauthorizedError(reason="revoked")`.
5. **Privilege Boundary Integrity:** When an active token is revoked, `AuthStore` inspects whether it held HID capabilities (`mouse`, `keyboard`, `touch`) and was exercised within the last 30 seconds, setting `had_recent_hid=True` in the `TOKEN_REVOKED` audit payload to alert administrators of potential unreleased physical keystrokes or mouse states.

---

## 5. Final Certification Verdict

- **Overall Grade:** `A`
- **Specification Compliance:** 100%
- **Defects Discovered:** 0
- **Missing Proof Artifacts:** 0
- **Production Readiness Status:** `READY`

The implementation satisfies every literal Definition of Done criterion and all Mandatory Feature Unit Tests with overwhelming forensic proof. Ticket `PIKVMMCP-2` is certified production-ready.
