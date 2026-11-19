# Maintainer: Adam Outler <adamoutler@gmail.com>

pkgname=kvmd-mcp-thirdparty
pkgver=0.1.0
pkgrel=1
pkgdesc="PiKVM - Model Context Protocol (MCP) Server (third-party)"
url="https://github.com/adamoutler/kvmd-mcp-thirdparty"
license=(GPL-3.0-or-later)
arch=(any)
depends=(
	"python>=3.14"
	"python<3.15"
	kvmd
	python-aiohttp
	python-pillow
)
makedepends=(
	python-build
	python-installer
	python-wheel
	python-setuptools
)
install=$pkgname.install
source=(
	"$pkgname-$pkgver.tar.gz::$url/archive/v$pkgver.tar.gz"
	"$pkgname.install"
)
md5sums=(
	SKIP
	SKIP
)

build() {
	cd "$srcdir/$pkgname-$pkgver"
	python -m build --wheel --no-isolation
}

package() {
	cd "$srcdir/$pkgname-$pkgver"
	python -m installer --destdir="$pkgdir" dist/*.whl

	install -Dm644 systemd/kvmd-mcp.service "$pkgdir/usr/lib/systemd/system/kvmd-mcp.service"
	install -Dm644 systemd/kvmd-mcp.sysusers "$pkgdir/usr/lib/sysusers.d/kvmd-mcp.conf"

	install -dm755 "$pkgdir/usr/share/kvmd/extras/mcp"
	install -Dm644 extras/mcp/manifest.yaml extras/mcp/nginx.ctx-http.conf extras/mcp/nginx.ctx-server.conf "$pkgdir/usr/share/kvmd/extras/mcp/"

	install -dm755 "$pkgdir/usr/share/kvmd/web/extras/mcp/admin"
	install -Dm644 web/extras/mcp/admin/index.html web/extras/mcp/admin/mcp.css web/extras/mcp/admin/mcp.js web/extras/mcp/admin/mcp.svg "$pkgdir/usr/share/kvmd/web/extras/mcp/admin/"

	install -dm755 "$pkgdir/usr/share/kvmd/web/extras/mcp/approve"
	install -Dm644 web/extras/mcp/approve/index.html web/extras/mcp/approve/approve.css web/extras/mcp/approve/approve.js "$pkgdir/usr/share/kvmd/web/extras/mcp/approve/"

	install -dm700 "$pkgdir/var/lib/kvmd-mcp"
}
