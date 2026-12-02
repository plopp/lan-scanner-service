# lan-scanner-service

A small, fast web interface for a network scanner on the LAN. Preview the glass, scan
pages one after another, pick pages in the order you want, and download a multi-page PDF.

- **No dependencies:** one Python file using only the standard library, plus `scanimage`
  (SANE). It runs in a small Alpine image.
- **Fast PDFs:** the scanner already sends JPEG. Pages are stored as-is and embedded in the
  PDF without re-encoding (`DCTDecode`), so building a 20-page PDF takes a few milliseconds.
- **Fast thumbnails:** made with libjpeg-turbo's DCT-domain downscaling (`djpeg -scale 1/8`).
- **Real progress:** the scan line follows the data coming from the scanner.
- **One scan at a time:** scans are serialized. A second device sees "Scanning…" instead of
  colliding, and a running scan can be cancelled.

## Use

1. **Preview** makes a quick 75 dpi scan of the whole glass. Drag on it to scan only part of
   the glass, and click **Full glass** to reset.
2. Optionally type a **page name**, then press **Scan page** (or `S`, or Enter in the name field).
   Repeat for every page. To rename a page later, click its title on the card.
3. Click pages to select them. The number on each page is its position in the PDF, so the
   order you click is the page order.
4. **Download PDF** gives the selected pages, or all pages if none are selected. Each page
   also has its own JPG / PDF download, rotate, full-size view and delete buttons.

Pages are kept on the server until you delete them.

While a scan runs, the line on the preview follows the real progress. It's based on the
image data actually received from the scanner, not a guess from a timer.

## Deploy

Requirements: a Linux host on the same network as the scanner, and a SANE backend that
supports the scanner. See [supported devices](http://www.sane-project.org/sane-supported-devices.html).
Many network MFPs from Samsung, Xerox and HP (ex-Samsung models) use `xerox_mfp`. Most
modern driverless scanners (eSCL / AirScan) work with [`sane-airscan`](https://github.com/alexpevzner/sane-airscan).

### 1. Find your scanner's device string

```sh
scanimage -L
# device `xerox_mfp:tcp 192.168.1.50 9400' is a Samsung M2070 Series multi-function peripheral
```

The text between the quotes is your `SCANNER_DEVICE`. A network scanner that isn't listed
has to be added to its backend's config first. For `xerox_mfp`, add the line
`tcp <printer-ip> 9400` to `/etc/sane.d/xerox_mfp.conf`. When the service runs, it writes this
config for itself.

### 2a. Install as a systemd service (recommended)

```sh
sudo apt install python3 sane-utils libjpeg-turbo-progs    # Debian/Ubuntu
git clone <this repo> && cd lan-scanner-service
sudo ./install.sh                                          # creates /etc/default/lan-scanner
sudoedit /etc/default/lan-scanner                          # set SCANNER_DEVICE
sudo systemctl restart lan-scanner
# → http://<host>:8090
```

`install.sh` copies the app to `/opt/lan-scanner-service` and installs
`deploy/lan-scanner.service`. The service runs as an unprivileged dynamic user and keeps
pages in `/var/lib/lan-scanner`. **To update:** `git pull && sudo ./install.sh`.
Logs: `journalctl -u lan-scanner`.

### 2b. Or run with Docker

```sh
cp .env.example .env        # set SCANNER_DEVICE
docker compose up -d --build
```

The image is Alpine with only the `xerox_mfp` backend. For another scanner, change the
`sane-backend-*` package in the `Dockerfile` (or add `sane-airscan`). Pages are kept in
`./data`.

### Configuration

| variable         | default                                           |
|------------------|---------------------------------------------------|
| `SCANNER_DEVICE` | empty = first scanner SANE finds at startup       |
| `PORT`           | `8090`                                            |
| `SCANIMAGE`      | `scanimage` (path to a specific SANE build)       |
| `SCAN_TIMEOUT`   | `300` seconds                                     |
| `DATA_DIR`       | `/var/lib/lan-scanner` (systemd), `/data` (Docker) |
| `ACCESS_LOG`     | unset (set to anything to log requests)           |

For a network device, the service writes its own SANE config to `$DATA_DIR/sane.d` and
points `SANE_CONFIG_DIR` at it. Only the one backend is loaded, so device lookup takes about
1 s, and `/etc/sane.d` is left alone.

### Old distributions: build a newer SANE

The `xerox_mfp` backend in SANE 1.1.1 (Ubuntu 22.04) hangs on network scans. 1.4.0 works.
Debian 12 / Ubuntu 24.04 and newer are fine. On older systems, build just the backend you
need into `/opt/sane` and point `SCANIMAGE` at it:

```sh
sudo apt install build-essential pkg-config libjpeg-turbo8-dev
curl -LO https://gitlab.com/-/project/429008/uploads/843c156420e211859e974f78f64c3ea3/sane-backends-1.4.0.tar.gz
echo "f99205c903dfe2fb8990f0c531232c9a00ec9c2c66ac7cb0ce50b4af9f407a72  sane-backends-1.4.0.tar.gz" | sha256sum -c
tar xzf sane-backends-1.4.0.tar.gz && cd sane-backends-1.4.0
BACKENDS=xerox_mfp ./configure --prefix=/opt/sane --sysconfdir=/opt/sane/etc --localstatedir=/var \
  --disable-locking --without-usb --without-snmp --without-avahi --without-libcurl \
  --without-poppler-glib --without-v4l --without-gphoto2 --disable-nls --disable-static
make -j"$(nproc)" && sudo make install
echo "SCANIMAGE=/opt/sane/bin/scanimage" | sudo tee -a /etc/default/lan-scanner
sudo systemctl restart lan-scanner
```

## API

| method | path                         |                                            |
|--------|------------------------------|--------------------------------------------|
| GET    | `/api/status`                | busy, reachable, device, and while scanning `progress` (0–1), `phase`, `area` |
| POST   | `/api/preview`               | 75 dpi grey scan → `/preview.jpg`          |
| POST   | `/api/scan`                  | `{resolution, mode, name, area:{l,t,w,h}}`  |
| POST   | `/api/cancel`                | stop the running scan                      |
| GET    | `/api/pages`                 | list pages                                 |
| POST   | `/api/pages/<id>/rotate`     | `{deg: 90}`                                |
| POST   | `/api/pages/<id>/name`       | `{name: "..."}`                            |
| POST   | `/api/pages/delete`          | `{ids: [...]}`                             |
| GET    | `/api/pdf?ids=a,b,c&name=x`  | PDF with pages in the order of `ids`       |
| GET    | `/pages/<id>.jpg[?dl]`       | original JPEG                              |

There's no authentication: it's meant for a trusted home LAN only.

## License

MIT, see [`LICENSE`](LICENSE). The icons come from Lucide (ISC), see
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
