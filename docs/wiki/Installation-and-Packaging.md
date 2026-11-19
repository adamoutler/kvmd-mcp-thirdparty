# Installation and Packaging Guide

This guide covers deployment procedures for `kvmd-mcp-thirdparty` on Arch Linux ARM appliances running PiKVM OS, as well as configuration for the dedicated HTTPS port 8443.

---

## Packaging Overview

The project provides three installation mechanisms:
1. **Arch Linux ARM Package (`PKGBUILD`)**: Native `pacman` binary package integrating with the PiKVM operating system and `pikvm-packages` build infrastructure.
2. **Automated Shell Installer (`install.sh`)**: Unattended deployment script that builds and installs the wheel package into a persistent virtual environment.
3. **Manual Development Deployment**: Standard Python `uv` virtual environment for testing and development.

---

## Method 1: Arch Linux ARM Binary Package (Recommended)

Building and installing via `makepkg` produces a package managed by `pacman`.

### Build Package
On the PiKVM host or Arch Linux ARM build chroot:

```bash
# Switch filesystem to read-write mode
rw

# Navigate to package directory
cd /path/to/kvmd-mcp-thirdparty

# Build package without running as root
makepkg -sri --noconfirm

# Switch filesystem back to read-only mode
ro
```

### Installation from Pre-Built Package
If building via the centralized `pikvm-packages` pipeline:

```bash
rw
pacman -U kvmd-mcp-thirdparty-*.pkg.tar.xz --noconfirm
systemctl enable --now kvmd-mcp
ro
```

---

## Method 2: Standalone Shell Installer (`install.sh`)

For appliances without a full package development chroot, `install.sh` automates the entire process:

```bash
rw
chmod +x ./install.sh
sudo ./install.sh
ro
```

### What `install.sh` Does:
1. Verifies root privileges and checks filesystem state.
2. Creates the `kvmd-mcp` system user and adds required group memberships (`kvmd-nginx`, `kvmd-selfauth`, `kvmd-pst`).
3. Creates persistent state directories in `/var/lib/kvmd-mcp/` and runtime directory `/run/kvmd-mcp/`.
4. Installs the Python package wheel into `/usr/lib/kvmd-mcp/` or system site-packages.
5. Installs the Nginx configuration snippet into `/etc/kvmd/nginx/conf.d/mcp.conf` or `/etc/kvmd/nginx.ctx-server.d/mcp.conf`.
6. Installs static Web UI assets into `/usr/share/kvmd/extras/mcp/`.
7. Reloads systemd and starts `kvmd-mcp.service`.

### Uninstallation (`uninstall.sh`)
To completely remove the daemon and restore original Nginx configurations:

```bash
rw
chmod +x ./uninstall.sh
sudo ./uninstall.sh
ro
```

---

## Dedicated Port 8443 Configuration (`kvmd-mcp-mkconf`)

By default, the daemon is accessible under the subpath `/extras/mcp/` on port 443. To provide AI agents with a standard root-level endpoint (`https://<pikvm>:8443/mcp`), the package includes the configuration generator utility `kvmd-mcp-mkconf`.

### Configuration Generator Usage

```bash
# Generate Nginx configuration for port 8443
sudo kvmd-mcp-mkconf --output /run/kvmd-mcp/mcp-server.http.conf --port 8443

# Reload Nginx to activate changes
systemctl reload kvmd-nginx
```

### IPv6 Safety Invariant
The `kvmd-mcp-mkconf` tool inspects `/proc/net/if_inet6` before emitting directives:
- If IPv6 is active in the running Linux kernel, it emits:
  ```nginx
  listen 0.0.0.0:8443 ssl;
  listen [::]:8443 ssl;
  ```
- If IPv6 is disabled or unsupported, it emits only the IPv4 directive:
  ```nginx
  listen 0.0.0.0:8443 ssl;
  ```
This prevents Nginx startup failure on appliances with IPv6 disabled via kernel command line parameters (`ipv6.disable=1`).

---

## Pulling the Server TLS Certificate with Local Tools

When AI agents connect over HTTPS to a PiKVM appliance using a self-signed or local CA certificate, pull the active certificate chain directly from the PiKVM TLS handshake using local `openssl` or `python3` tools:

```bash
# Pull full TLS certificate chain from port 443 (or port 8443):
openssl s_client -connect <pikvm-host>:443 -showcerts </dev/null 2>/dev/null \
  | awk '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/' > /tmp/pikvm-server.crt

# Export CA environment variables for curl, Python, and Node.js clients:
export CURL_CA_BUNDLE=/tmp/pikvm-server.crt
export SSL_CERT_FILE=/tmp/pikvm-server.crt
export REQUESTS_CA_BUNDLE=/tmp/pikvm-server.crt
export NODE_EXTRA_CA_CERTS=/tmp/pikvm-server.crt
```

Port 8443 shares the active HTTPS certificates configured in `/etc/kvmd/nginx/ssl.conf` (`/etc/kvmd/nginx/ssl/server.crt` and `/etc/kvmd/nginx/ssl/server.key`), ensuring identical cryptographic identities across both port 443 and port 8443.

---

## Service Verification & Status Inspection

After installation, verify that the daemon and its Unix domain sockets are operational:

```bash
# Check systemd service status
systemctl status kvmd-mcp

# Verify active Unix domain sockets
ls -l /run/kvmd-mcp/
# Expected:
# srw-rw---- 1 kvmd-mcp kvmd-nginx 0 Nov 19 14:00 admin.sock
# srw-rw---- 1 kvmd-mcp kvmd-nginx 0 Nov 19 14:00 mcp.sock

# Check daemon startup logs
journalctl -u kvmd-mcp -n 50 --no-pager
```
