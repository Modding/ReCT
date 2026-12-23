# ReCT operator guide

**English** · [Deutsch](../de/betriebshandbuch.md) · [User guide](user-guide.md)

This guide is for people who run a ReCT server: for their own system, for family and friends,
or as a public instance. How to use the web app is in the [user guide](user-guide.md).

> ReCT is an independent community open-source project and is not affiliated with
> RCT Power GmbH. Use at your own risk. To the extent permitted by law, the authors accept no
> liability and give no warranty, in particular not for damage to inverters, batteries or the
> electrical installation. Redirecting the inverter writes values to the device and is solely
> your responsibility.

## Contents

1. [How it works](#how-it-works)
2. [Requirements](#requirements)
3. [Install](#install)
4. [Reverse proxy and Cloudflare](#reverse-proxy-and-cloudflare)
5. [Redirect the inverter](#redirect-the-inverter)
6. [Administration](#administration)
7. [Update](#update)
8. [Backup and restore](#backup-and-restore)
9. [Troubleshooting](#troubleshooting)
10. [Screenshots for this guide](#screenshots-for-this-guide)

## How it works

The inverter keeps an outgoing TCP connection to its "portal server". Originally that was the
manufacturer's portal. After the redirect it is your ReCT server.

```
Inverter (master) ──TCP 8899──▶ ReCT ◀──HTTPS── reverse proxy ◀── browser / app / API
```

- The inverter pushes its values on its own, about every 20 seconds, and reconnects every
  5 minutes. ReCT never changes a setting of the inverter. In master/slave systems ReCT reads
  the slave values from the master with read requests over the same connection. To fill gaps
  in the history, an admin can have ReCT read the inverter's own logs (see History import under
  Administration).
- One container, one process: port 8899 for the inverters, port 8021 for web app and API.
- Storage: live values only in memory; 5-minute means (365 days by default) and day totals
  (without limit) in SQLite. Roughly 10 MB per system and year. Raw data and the WLAN
  settings of the inverter (including the WLAN password) are never stored.

## Requirements

- A Linux server with Docker and Docker Compose, reachable from the internet.
- **A fixed public IP address.** DynDNS is not reliable: as far as we know, the inverter
  resolves the host name only when it starts or when its network settings are saved, and keeps
  dialling the old address after a change. Without a fixed address, connect the
  inverter's network to the server with a VPN (e.g. WireGuard between the routers) and enter
  the server's internal address.
- **TCP port 8899 open** to the internet. The inverters connect to it.
- **Two host names** (or one for each purpose):
  - one for the inverters, e.g. `portal.example.org`, **DNS only** (no Cloudflare proxy);
    at most 31 characters, because the inverter stores at most 31;
  - one for the web app, e.g. `rect.example.org`, behind a TLS reverse proxy; Cloudflare
    proxy allowed.
- A reverse proxy with TLS (HAProxy, nginx, Caddy, Traefik …).

## Install

```sh
git clone https://github.com/Modding/ReCT.git
cd ReCT
cp .env.example .env
nano .env                       # set ADMIN_PASSWORD (at least 8 characters)
docker compose up -d --build
docker compose logs -f rect     # shows "ingest on :8899, web on :8021"
```

Settings in `.env`:

| Variable | Default | Meaning |
|----------|---------|---------|
| `ADMIN_USERNAME` | `admin` | First admin account, created on the first start |
| `ADMIN_PASSWORD` | – | Its password. **Empty it after the first start**: it is stored in plain text. |
| `ALLOW_REGISTRATION` | `false` | Let people create their own account on the sign-in page |
| `COOKIE_SECURE` | `true` | Session cookie over HTTPS only. `false` only for local tests over HTTP. |
| `CLIENT_IP_HEADER` | – | Header with the visitor's address, set by the proxy: `CF-Connecting-IP` behind Cloudflare, `X-Forwarded-For` behind HAProxy/nginx. Then failed sign-ins only lock the attacker's address, not the user for everyone. Only set it if port 8021 is reachable through this proxy alone. |
| `TZ` | `Europe/Berlin` | Time zone for days in the history |
| `RETENTION_DAYS` | `365` | Days to keep the 5-minute values. Day totals are kept forever. |
| `BACKUP_KEEP` | `3` | Daily backups to keep, see [Backup and restore](#backup-and-restore). `0` turns them off. |
| `WEB_PUBLISH` | `127.0.0.1:8021` | Where port 8021 is published. Keep `127.0.0.1` if the proxy runs on the same host. |

Firewall: open TCP 8899 to everybody. Do not open 8021; only the reverse proxy reaches it.
Port scanners from the internet will connect to 8899 too. ReCT drops anything that is not a
valid inverter frame and accepts at most 10 connections per IP.

The inverters' protocol has no authentication: anyone can claim any serial number. ReCT limits
this:

- Values of a system come over one connection. A second connection with the same serial
  number from another address is refused (log: "second connection … refused").
- A new system is only "registered" once the admin assigns it or approves a request. Until
  then ReCT keeps it in memory only (at most 200 at once) and stores nothing of it. The history
  import fetches the data up to the assignment from the inverter. After a restart of ReCT it
  shows up again as soon as it reconnects (≤ 5 minutes).
- At most 3 new serial numbers per address and day. Registered systems without a user that
  sent nothing for 30 days are forgotten together with their data.
- Users get a system only after the admin approves their request (see
  [Administration](#administration)).

## Reverse proxy and Cloudflare

The web app needs HTTPS: the session cookie is only sent over HTTPS. The live view is a
long-lived Server-Sent Events stream with a keep-alive every 20 seconds, so the proxy must
not buffer it and must allow at least 60 seconds of idle time.

**HAProxy**

```haproxy
frontend https_in
    mode http
    bind :443 ssl crt /etc/haproxy/certs/
    use_backend rect_web if { hdr(host) -i rect.example.org }

backend rect_web
    mode http
    timeout server 60s
    server rect 127.0.0.1:8021
```

**Caddy**

```caddy
rect.example.org {
    reverse_proxy 127.0.0.1:8021 {
        flush_interval -1
    }
}
```

**nginx**

```nginx
location / {
    proxy_pass http://127.0.0.1:8021;
    proxy_set_header Host $host;
    proxy_buffering off;
    proxy_read_timeout 60s;
}
```

**Cloudflare** (web host name only):

- Proxy status "Proxied", SSL mode "Full (strict)" with an origin certificate on your proxy.
- Turn off **Rocket Loader** and **Email Address Obfuscation**. They inject scripts that the
  Content Security Policy of ReCT blocks.
- The host name for the inverters must stay **DNS only**: Cloudflare does not pass raw TCP on
  port 8899.
- Set `CLIENT_IP_HEADER=CF-Connecting-IP` and let the proxy accept connections from
  [Cloudflare addresses](https://www.cloudflare.com/ips/) only; otherwise the header can be faked.

## Redirect the inverter

The inverter must use your server as its portal server. The manufacturer's app does not
reliably take over a changed address, so ReCT has a small tool for it.

> **Warning.** The tool writes three values into the inverter. Read the values first, keep
> the backup file, and do it only on your own system. Use at your own risk.

You need a computer in the same network as the inverter, with Python 3.9 or newer.

1. **Find the IP address of the inverter**, e.g. in the device list of your router. In
   master/slave systems use only the **master**; the slaves stay as they are.
2. **Install the tool** in a copy of the repository:

   ```sh
   pip install -r tools/requirements.txt
   ```

3. **Read the current values** (changes nothing):

   ```sh
   python tools/redirect.py 192.168.1.50 --show
   ```

4. **Redirect** to the host name for the inverters:

   ```sh
   python tools/redirect.py 192.168.1.50 --server portal.example.org
   ```

   The tool shows old and new values and asks for confirmation: type `YES` (`JA` when it
   runs in German; choose with `--lang en` or `--lang de`). It saves the old values to `rect-backup-<serial>-<time>.json`, writes only
   `wifi.server_ip`, `wifi.server_port` and `wifi.connect_to_server`, and reads them back.
   Keep the backup file.
5. **Make it permanent.** Open the network settings of the inverter in the manufacturer's app
   and save them once without changes; the app reports writing and flashing. Without this
   step the old address returns after the next restart of the inverter.
6. **Check.** Within a few minutes the server log shows `new inverter <serial>`:

   ```sh
   docker compose logs -f rect
   ```

7. **Add the system** in the web app: either the owner sends a request with the serial
   numbers (see the [user guide](user-guide.md#add-a-system)) and the admin approves it, or the
   admin assigns it directly.

**Undo:**

```sh
python tools/redirect.py 192.168.1.50 --restore rect-backup-<serial>-<time>.json
```

Then save the network settings in the manufacturer's app again, as in step 5.

## Administration

<img src="../images/en/admin.png" width="700" alt="Administration">

Admins find "Administration" in the menu.

**Users.** Create users with a password, reset passwords, delete users. A deleted user loses
all their API keys.

**Requests to add a system.** When a user adds a system with the serial numbers, a request
appears here; the menu shows the number of open requests. It lists the user, the system,
whether it is connected, from which address, and since when ReCT knows it. Anyone who
connects to port 8899 as an inverter can claim these serial numbers, so only approve requests
from people you know and who own the system.

**Assign systems.** Choose a system next to the user and click "Assign". The × on a chip
removes the access. Systems without a battery can only be assigned here, because adding a
system yourself needs a battery serial number.

**Systems.** All registered inverters and all connected ones, with online status, time of the
last data and the users who see them. "not registered": connected, but not assigned to an
account yet; ReCT stores its data only from the assignment on.

**History import.** The inverter keeps logs of its own: 5-minute values for roughly the last
one to three months and day totals much further back. Only an admin starts the import, with
"Import history" below the system. It begins about a minute later while the inverter is
connected. If the inverter stops answering, ReCT tries again after 5 minutes, and after a
reconnect, until the import is complete. Below each system you see what was added.

The import fills only whole past days without any data, for example before ReCT existed. A day
ReCT recorded, even in part, stays exactly as it is for the import. The running day is never
imported. Days an earlier import wrote count as imported, and so does every day before
the inverter first connected to ReCT: a new import completes missing values there.

**Filling gaps.** If 5-minute values of the last 7 days are missing, for example because the
server or the connection was down (update, restart, internet outage), ReCT fetches them from
the 5-minute log on its own as soon as the inverter is connected again. No admin is needed.
ReCT checks at most every 10 minutes, adds only missing values and leaves recorded ones as they
are; the running day is filled too, except for the two latest 5-minute values. What the log
does not have (e.g. the inverter was off) ReCT does not ask for again until the next restart.
In master/slave systems filled gaps lack the PV and battery of the slaves.

- **Clock.** The logs carry the time of the inverter's own clock. ReCT reads that clock every
  5 minutes and converts the times, also if the clock is some hours off; the log of the
  server shows `inverter clock is … h from UTC`. If the clock is not set at all, import and gap
  filling wait. Should you correct the inverter's clock, import the history first: older
  log entries keep the old time.
- **Correction of older imports.** Versions before 2026-12-23 stored values from the logs some
  hours too late. ReCT moves them once on its own and first writes a copy of the
  database to `data/backup/before-log-times.db`; delete it when everything looks right.
- A log is read by a WRITE frame that carries only a timestamp, sent to one of the
  `logger.*_log_ts` ids. That selects what to read and changes no setting. ReCT sends WRITE
  frames to no other id; the code refuses any other id.
- The logs know only the inverter that answers. In master/slave systems imported days lack the
  PV and battery of the slaves until you upload their history (see Slave history); house
  consumption is still complete.
- Day logs have no battery figures, and their days are days of the inverter's clock. If that clock
  is wrong, an imported day is shifted by as much. Days within the 5-minute log are
  computed from the 5-minute values.
- The first import reads a few hundred small answers, spread over several connections.

**Slave history.** The master passes on only small log answers of its slaves, so ReCT cannot
read their logs over the portal connection. `tools/slave_history.py` reads them directly from
the slave. Run it once on a computer in the same network as the slave (Windows, macOS or
Linux, Python 3.9 or newer); it takes a few minutes:

```sh
pip install -r tools/requirements.txt
python tools/slave_history.py 192.168.1.51
```

It writes `rect-slave-history-<serial>.json`. Upload the file with "Upload slave history"
below the master (shown for systems with slaves; the master must be connected). Run the
history import of the master first: the upload adds the slave only to imported days, never to
days ReCT recorded, which contain the slaves already.

- 5-minute values: the slave's PV power and battery power are added, the SOC becomes the mean
  of the devices. Days with only day totals get the slave's PV energy.
- Every slave is added once per day: uploading the same file again changes nothing. For
  several slaves, run the tool and upload once per slave.
- Like the import, the tool reads logs with WRITE frames that carry only a timestamp, to the
  `logger.*_log_ts` ids; it changes no setting.

**API access.**

| Mode | Effect |
|------|--------|
| Off (default) | Nobody can create keys; existing keys are blocked. |
| All users | Every user can create keys. |
| Only users I enable | A button "Enable API" / "Revoke API" appears next to each user. |

Under each user, "API keys" lists their keys. Lock, unlock or delete them there. Turning
access off or revoking it blocks the keys at once without deleting them.

**Data export.** Same three modes as API access: off (default), all users, or only users you
enable with "Enable export" / "Revoke export". Users export only the systems they see. ReCT
builds at most two exports at once, each user at most 10 per 10 minutes. The file is built in
a temporary file under `/tmp` in the container, then streamed; a complete export of one
system for a year takes a few MB.

**Notifications.** Same three modes: off (default), all users, or only users you enable with
"Allow notifications" / "Revoke notifications". Push messages need no setup: ReCT creates
its key (VAPID) on first start and keeps it in the database; a new key would sign out every
device. Set `PUSH_CONTACT` in `.env` to an address push services can reach you at,
`mailto:you@example.org` or `https://example.org` (no path). In the same card, the ntfy
server (https only, e.g. `https://ntfy.sh` or your own) lets users get messages there too;
empty turns ntfy off. ReCT sends requests only to the push services of Google, Mozilla, Apple
and Microsoft and to this ntfy server.

**Economics.** Same three modes, "Allow economics" / "Revoke economics". Users with access
enter the prices of the systems they see. For dynamic tariffs with exchange prices ReCT
fetches day-ahead prices from `api.awattar.de` / `api.awattar.at` every 3 hours, only for
sources in use, up to one year back. Only the price request leaves the server, no data of a
system.

**Forecast & expected yield, battery health, monitoring, reports.** The same three modes each.
For the forecast ReCT fetches the irradiance from `api.open-meteo.com` every hour and the
expected yield from `re.jrc.ec.europa.eu` (PVGIS) once per system, only for systems with a
location and only while the forecast is not off. Only the location rounded to about 1 km and
the geometry of the PV arrays leave the server. Open-Meteo is free for non-commercial use,
without a key. Only operators who run ReCT commercially need a plan
([open-meteo.com/en/pricing](https://open-meteo.com/en/pricing)) and enter the key in the
administration under "Forecast & expected yield" or as `OPEN_METEO_KEY` in `.env` (wins). With
a key ReCT uses `customer-api.open-meteo.com` by itself; the key is never shown again.
The inverter sends battery, insulation, grid voltage and feed-in limit anyway; ReCT keeps one
value per day of them (table `daily_stats`), with no extra requests to the inverter.

**Branding.** One branding for the whole instance: name (title, login page, app name), footer
text, accent colour and the background, card and text colours for light and dark mode. ReCT
refuses colours that are hard to read (WCAG contrast). The logo (PNG, JPEG or WebP, at least
128 pixels, ideally square and 512 pixels or more) becomes the app icons, the favicon and the
logo on the login page; ReCT encodes every file anew, without metadata, and stores them in
`/data/brand`. SVG is not accepted because it can contain scripts. Installed apps often show a
new name or icon only after reinstalling. The link to the source code and the note that ReCT
is not affiliated with RCT Power always stay visible (AGPL-3.0). Do not use the name, logo or
colours of RCT Power or other companies without permission.

<img src="../images/en/admin-brand.png" width="600" alt="Branding">
<img src="../images/en/branded.png" width="300" alt="Example of a branded instance">

**Legal notice and privacy policy.** For an instance used by others, German law usually
requires both. Enter a link to an external page, or the text as HTML; ReCT then serves it at
`/legal/imprint` and `/legal/privacy`. A link wins over HTML; both empty hides the entry. The
links appear at the bottom of every page, also before sign-in. ReCT keeps only text markup
of the HTML (headings, paragraphs, lists, tables, emphasis, links to http(s), mailto and tel);
scripts, styles, forms, images and attributes are dropped.

**Self-registration.** With `ALLOW_REGISTRATION=true`, people create their own account. They
only see systems the admin grants them after a request. New accounts are limited to 5 per
hour and address (without `CLIENT_IP_HEADER`: 5 per hour in total).

## Update

```sh
cd ReCT && git pull --ff-only && docker compose up -d --build && docker image prune -f
```

Database changes happen automatically on start. `docker image prune -f` removes old images.
Browsers and installed apps load the new version on their own; the version code at the
bottom of each page shows what is running.

## Backup and restore

All data is in the folder `data` next to `docker-compose.yml` (in the container: `/data`): the
database `rect.db`, the backups in `backup` and the logo in `brand`. The folder belongs to the user
ReCT runs as (10001), so reading it on the host needs `sudo`. Git ignores it.

**Coming from an older version** with the Docker volume `rect-data`: the first start after the
update copies its data to `data`. The volume stays unchanged as a safety net and is not used
any more after that.

**Automatic backup.** Once a day from 2:00 ReCT writes a complete, checked copy of the database
to `data/backup/rect-YYYY-MM-DD.db` while running and keeps the newest three (`BACKUP_KEEP`).
These copies are on the same disk as the database: they help against a broken database or a
failed update, not against a lost disk. So copy them to another machine regularly:

```sh
sudo rsync -a data/backup/ user@other-host:rect-backup/
```

**Backup right now**, e.g. before an update (replaces the one of today):

```sh
docker compose exec rect python -m rect.backup
```

The logo of the [branding](#administration) is not in the database but in `data/brand`.

**Restore:**

```sh
docker compose stop rect
sudo rm -f data/rect.db-wal data/rect.db-shm
sudo cp data/backup/rect-2026-01-01.db data/rect.db
docker compose up -d
```

The old journal files (`-wal`, `-shm`) must go with the old database; otherwise SQLite would
apply them to the restored file.

The backup contains password hashes, the hashes of API keys and the history of all systems.
Store it like other personal data.

## Troubleshooting

**Is the server running?** `/health` answers `ok` without sign-in (503 when the server
stands still), also for external monitoring. Docker checks it every 30 seconds;
`docker compose ps` shows `healthy`. If the server hangs for more than 5 minutes, it ends itself
and Docker starts it again; the log then says where it hung.

**The inverter does not connect.**

- `docker compose logs -f rect` shows no `new inverter` line.
- Read the settings with `python tools/redirect.py <ip> --show`: is your host name there,
  port 8899, connection on?
- Did you save the network settings in the manufacturer's app afterwards?
- Does the host name resolve to your server, and is it DNS only?
- Has the public IP address of the server changed? The inverter keeps using the old one until it
  restarts or its network settings are saved again; see [Requirements](#requirements).
- Is TCP 8899 open? From outside: `nc -vz portal.example.org 8899`.

**The live view stays at "Waiting for data …" or freezes.** The proxy buffers the event stream
or closes it too early. Turn buffering off and set the timeout to at least 60 seconds; see
[reverse proxy](#reverse-proxy-and-cloudflare).

**The page is blank behind Cloudflare.** Rocket Loader or Email Address Obfuscation is on.

**Sign-in fails although the password is right.** Over plain HTTP the browser does not send
the secure cookie. Use HTTPS, or for a local test set `COOKIE_SECURE=false`.

**Values look wrong.** Compare with the "Details" tab: it shows the raw values of the
inverter. Signs: grid + import / − export, battery + discharging / − charging.

## Screenshots for this guide

The pictures are generated from a demo instance with invented data, never from a real system:

```sh
pip install -r server/requirements.txt -r docs/requirements.txt
python -m playwright install chromium
python docs/screenshots.py            # or: python docs/screenshots.py --chrome
```

The script starts ReCT with a temporary database, simulates an inverter, signs in with
Playwright and saves the pictures to `docs/images/en` and `docs/images/de`.
