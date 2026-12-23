# ReCT

**English** · [Deutsch](README.de.md)

Free replacement for the discontinued manufacturer portal of RCT Power inverters:
the inverter connects to your own server, and the web interface shows live values and
history. Installable as a web app on your phone, in English and German.

**Documentation:** [user guide](docs/en/user-guide.md) · [operator guide](docs/en/operator-guide.md)

**The name:** ReCT contains *rekt*, slang for "wrecked" – like the old portal. And *re-* as in
"again": ReCT brings your system's data back.

> **Community open-source project, no liability.**
> ReCT is an independent, non-commercial community project and is not affiliated with
> RCT Power GmbH. All trademarks belong to their owners.
> Use it entirely at your own risk. To the extent permitted by law, the authors accept no
> liability and give no warranty of any kind, in particular not for damage to inverters,
> batteries or the electrical installation, lost yield, wrong readings or data loss.
> Redirecting the inverter writes values to the device and is solely your responsibility.

## Architecture

One container, one process, two ports:

| Port | Purpose |
|------|---------|
| 8899 | Portal connection of the inverters (raw TCP, not through Cloudflare) |
| 8021 | Web interface and API (behind HAProxy/Cloudflare) |

The inverter sends its values on its own (live values about every 20 s; it reconnects
every 5 minutes). The server never changes a setting of the inverter. The only WRITE frames
it sends ask the inverter's own logs for history (a timestamp to a log id); see the operator
guide, "History import".

Master/slave systems: only the master connects to ReCT, as with the old portal. The master
does not push the values of its slaves (PV, battery, SOC); ReCT reads them every 20 s with
`READ` over the same connection (`net.n_slaves`, `net.slave_data`, `net.slave_p_total`,
`net.soc_av`). ReCT sends no other commands.

Little is stored:

- Live values in memory only.
- 5-minute means (PV per string, external/S0, consumption, grid, battery, SOC), 365 days by default.
- Day totals (generation, consumption, import, export, battery) without limit.
- No raw data. `wifi.*` (which includes the WLAN password) is discarded.

About 30 KB per system and day, roughly 10 MB per system and year (SQLite in the folder `data` next to `docker-compose.yml`).

## Start

```sh
cp .env.example .env      # set ADMIN_PASSWORD
docker compose up -d --build
docker compose logs -f rect
```

On the first start ReCT creates the admin account from `.env`. Empty `ADMIN_PASSWORD`
in `.env` afterwards: it is stored there in plain text and no longer needed.

## Update

```sh
git pull --ff-only && docker compose up -d --build && docker image prune -f
```

`docker image prune -f` removes old images; otherwise every build leaves another one behind.
The installed web app loads the new version the next time it is opened.

## Redirecting the inverter

The inverter must have the host name of your server (port 8899) set as its portal server
(`wifi.server_ip`). This host name must **not** go through Cloudflare (DNS only), because
Cloudflare does not pass raw TCP on port 8899.

The manufacturer's app does not reliably take over a changed portal address, so there is
`tools/redirect.py`. Run it on a computer in the same network as the inverter (in
master/slave systems only the **master**). It needs Python 3.9 or newer:

```sh
pip install -r tools/requirements.txt
python tools/redirect.py 192.168.1.50 --show                         # read only
python tools/redirect.py 192.168.1.50 --server rect.example.org      # redirect
python tools/redirect.py 192.168.1.50 --restore rect-backup-....json # undo
```

The tool shows the current values, asks before writing and saves the old values to a file
`rect-backup-<serial>-<time>.json`. It writes only `wifi.server_ip`, `wifi.server_port` and
`wifi.connect_to_server` and reads them back afterwards.

For master/slave systems, `tools/slave_history.py` reads the stored history of a slave for
upload to ReCT; see the operator guide (Slave history).

**Then, without fail:** open the network settings of the inverter in the manufacturer's app
and save them once without changes (the app reports writing and flashing). Only then are
the values permanent; otherwise the old address returns after a restart. A few minutes
later the server log shows `new inverter <serial>`.

## Pairing a system

- Users pair a system themselves with the serial number of the inverter **and** any battery
  serial number (BMS or module). The module order changes on every restart, so every battery
  serial number the system has ever reported counts. The system must already be connected
  to the server.
- Self-pairing only works while the system has no owner. After that, owners share it with
  other accounts under "Share system" (e.g. family), or the admin assigns it. This way nobody
  can take over an owned system with spoofed serial numbers.
- Systems without a battery are assigned by the admin under "Administration".
- Self-registration: `ALLOW_REGISTRATION=true`.

## API for your own dashboards

Users read the data of their systems with API keys, e.g. for Grafana, Home Assistant or
scripts. Keys can only read.

- The admin chooses under "Administration" → "API access": off (default), all users, or
  only users the admin enables one by one.
- Users create keys under "API keys" in the menu. Each key is valid for all of the user's
  systems (including ones shared later) or for a selection, and for JSON, Prometheus or both.
  The key is shown once and stored only as SHA-256.
- Users and the admin lock, unlock and delete keys. Turning API access off or revoking it
  for a user blocks the existing keys at once without deleting them.
- A key never sees more than its user: a system unlinked from the user drops out of all of
  the user's keys. At most 20 keys per user and 60 requests per key and minute.

```sh
curl -H "Authorization: Bearer rect_..." https://rect.example.org/api/v1/inverters
```

| Endpoint | Content |
|----------|---------|
| `GET /api/v1/inverters` | Systems of the key |
| `GET /api/v1/inverters/<sn>/live` | Live values, devices, faults, today's totals |
| `GET /api/v1/inverters/<sn>/day?date=YYYY-MM-DD` | 5-minute means of one day |
| `GET /api/v1/inverters/<sn>/month?month=YYYY-MM` | Day totals of one month |
| `GET /api/v1/metrics` | Prometheus text format |

Prometheus:

```yaml
scrape_configs:
  - job_name: rect
    scheme: https
    metrics_path: /api/v1/metrics
    scrape_interval: 30s
    authorization:
      credentials: rect_...
    static_configs:
      - targets: ["rect.example.org"]
```

Metrics: `rect_power_watts{source=...}`, `rect_battery_soc_percent`, `rect_energy_today_wh{kind=...}`,
`rect_online`, `rect_device_*` for master/slave systems and `rect_fault_active{code=...}`; each
with the label `inverter`.

## Data export

Users download the stored history of their systems under "Data export" in the menu: any
selection of systems, any period, 5-minute values, days or months, as CSV, JSON, Excel
(XLSX), LibreOffice (ODS) or InfluxDB line protocol, or everything as one ZIP file. The admin
turns it on under "Administration" → "Data export": off (default), all users, or only users
the admin enables. Details: [user guide](docs/en/user-guide.md#data-export).

## Notifications, economics and branding

- **Notifications:** push messages to the installed app or browser, optionally via ntfy, when
  a system goes offline, reports a fault or the battery drops below a threshold. No e-mail.
- **Economics:** savings, feed-in revenue, self-sufficiency and self-consumption per month and
  year, with fixed prices, time-of-use tariffs, uploaded CSV prices or day-ahead exchange
  prices from aWATTar.
- **Forecast & expected yield:** PV forecast for today and tomorrow (Open-Meteo) with good
  times for large consumers, and the expected yield per month (PVGIS) next to the actual one.
- **Battery health:** state of health, cycles, temperatures and the next calibration over time.
- **Monitoring:** insulation resistance, PV strings, grid voltage and feed-in limit, with the
  energy lost by limits and warnings when insulation or a string drops.
- **Reports:** monthly and yearly report, printable and as a notification.
- **Branding:** name, colours, logo and footer of an instance; the source link and the
  disclaimer always stay.

All of these have the same three modes as the API (off by default). Details:
[user guide](docs/en/user-guide.md#notifications), [operator guide](docs/en/operator-guide.md#administration).

## Legal notice and privacy policy

Running an instance for other people usually requires a legal notice (Impressum) and a
privacy policy in Germany. The admin enters both under "Administration": either as a link
to an external page or as HTML that ReCT serves at `/legal/imprint` and `/legal/privacy`.
The links appear at the bottom of every page, also before sign-in. The Content Security
Policy blocks scripts in the HTML.

## Security

- Passwords: scrypt (N=2^17, r=8, p=1) with a salt per password. Older hashes are
  recomputed on the next sign-in.
- Sessions: random 256-bit token, stored only as SHA-256; cookie `HttpOnly`, `Secure`,
  `SameSite=Lax`.
- Failed sign-in and pairing attempts are rate-limited; port 8899 accepts at most
  10 connections per IP.

## HAProxy and Cloudflare

Web interface under its own host name, e.g. `rect.example.org`, "Proxied" in Cloudflare,
SSL mode "Full (strict)" with an origin certificate in HAProxy:

```haproxy
frontend https_in
    mode http
    bind :443 ssl crt /etc/haproxy/certs/
    use_backend rect_web if { hdr(host) -i rect.example.org }

backend rect_web
    mode http
    # The live view is a long-lived Server-Sent Events stream with a ping every 20 s.
    timeout server 60s
    server rect 127.0.0.1:8021
```

Turn off **Rocket Loader** and **Email Address Obfuscation** in Cloudflare for this host
name: they inject scripts that the Content Security Policy blocks.

## Signs

| Value | Meaning |
|-------|---------|
| `g_sync.p_ac_grid_sum_lp` | + import, − export |
| `g_sync.p_acc_lp` | + battery discharging, − charging |
| `g_sync.p_ac_load_sum_lp` + `io_board.s0_external_power` | house consumption |

## Known limits

- The server needs a fixed public IP address (or a VPN): as far as we know, the inverter does not
  notice when the address behind the host name changes, so DynDNS is not reliable.
- The protocol has no authentication. Anyone who knows serial numbers can send data for
  someone else's system to the server.
- Faults arrive as 128 bits in `fault[0..3].flt`; fault number = field × 32 + bit. The
  descriptions come from the community documentation of
  [rctclient](https://rctclient.readthedocs.io/en/latest/inverter_faults.html), not from the
  manufacturer, and may differ between firmware versions.

## Languages

All texts of the web interface live in `server/static/assets/i18n/`: one JSON file per
language (`de.json`, `en.json`) plus `index.json` with the list for the language selector.
To add a language, copy `en.json`, e.g. to `fr.json`, translate it and add it to
`index.json` (`"fr": "Français"`). Missing keys fall back to English. The language is
selected at the bottom of every page; without a choice the browser language applies. The
version (`ReCT <hash>`) is shown there too: the server computes it from the files at start
and appends it to all links, so after an update no browser, phone or Cloudflare cache
serves old files.

## Tests

```sh
pip install -r server/requirements.txt
python server/tests/smoke_test.py   # server: frames, API, pairing, language files
python server/tests/browser_test.py # web app in a browser (needs server/tests/requirements.txt)
python tools/redirect_test.py       # redirect tool against a fake inverter
```

GitHub Actions runs all of them on every push, builds the Docker image and starts it.

## License

[AGPL-3.0](LICENSE). Anyone who modifies ReCT and runs it as a service for others must
publish the modified source code as well. ReCT uses
[rctclient](https://github.com/svalouch/python-rctclient) (GPL-3.0).
