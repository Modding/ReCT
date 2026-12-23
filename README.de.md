# ReCT

[English](README.md) · **Deutsch**

Freier Ersatz für das abgeschaltete Hersteller-Portal von RCT-Power-Wechselrichtern:
Der Wechselrichter verbindet sich mit deinem eigenen Server, die Weboberfläche zeigt
Livewerte und Verlauf. Installierbar als Web-App auf dem Handy, auf Deutsch und Englisch.

**Dokumentation:** [Benutzerhandbuch](docs/de/benutzerhandbuch.md) · [Betriebshandbuch](docs/de/betriebshandbuch.md)

**Der Name:** In ReCT steckt *rekt*, Slang für „kaputt, erledigt“ – wie das alte Portal. Und *Re-*
für „wieder“: ReCT bringt deine Anlagendaten zurück.

> **Community-Open-Source-Projekt, keinerlei Haftung.**
> ReCT ist ein unabhängiges, nicht kommerzielles Community-Projekt und steht in keiner
> Verbindung zur RCT Power GmbH. Alle Marken gehören ihren Inhabern.
> Die Nutzung erfolgt ausschließlich auf eigene Gefahr. Die Autoren übernehmen – soweit
> gesetzlich zulässig – keinerlei Haftung und Gewährleistung, insbesondere nicht für
> Schäden an Wechselrichter, Batterie oder Hausinstallation, für Ertragsausfall, falsche
> Messwerte oder Datenverlust. Das Umstellen des Wechselrichters schreibt Werte in das
> Gerät und geschieht allein in deiner Verantwortung.

## Aufbau

Ein Container, ein Prozess, zwei Ports:

| Port | Zweck |
|------|-------|
| 8899 | Portal-Verbindung der Wechselrichter (rohes TCP, nicht über Cloudflare) |
| 8021 | Weboberfläche und API (hinter HAProxy/Cloudflare) |

Der Wechselrichter sendet seine Werte von selbst (alle ~20 s Livewerte, alle 5 min
baut er die Verbindung neu auf). Der Server ändert nie eine Einstellung des Wechselrichters.
Seine einzigen WRITE-Befehle fragen die Logs des Wechselrichters nach Historie ab (ein
Zeitstempel an ein Log); siehe Betriebshandbuch, „Historie-Import“.

Master/Slave-Anlagen: Nur der Master verbindet sich mit ReCT, wie beim alten Portal.
Die Werte der Slaves (PV, Batterie, SOC) liefert der Master nicht von selbst; ReCT fragt
sie alle 20 s per `READ` über dieselbe Verbindung ab (`net.n_slaves`, `net.slave_data`,
`net.slave_p_total`, `net.soc_av`). Andere Befehle sendet ReCT nicht.

Gespeichert wird wenig:

- Livewerte nur im Speicher.
- 5-Minuten-Mittel (PV je String, Extern/S0, Verbrauch, Netz, Batterie, SOC), Standard 365 Tage.
- Tageswerte (Erzeugung, Verbrauch, Bezug, Einspeisung, Batterie) unbegrenzt.
- Keine Rohdaten. `wifi.*` (enthält u. a. das WLAN-Passwort) wird verworfen.

Etwa 30 KB pro Anlage und Tag, rund 10 MB pro Anlage und Jahr (SQLite im Ordner `data` neben der `docker-compose.yml`).

## Start

```sh
cp .env.example .env      # ADMIN_PASSWORD setzen
docker compose up -d --build
docker compose logs -f rect
```

Beim ersten Start legt ReCT das Admin-Konto aus `.env` an. Danach `ADMIN_PASSWORD`
in `.env` wieder leeren: Das Passwort steht dort im Klartext und wird nicht mehr gebraucht.

## Update

```sh
git pull --ff-only && docker compose up -d --build && docker image prune -f
```

`docker image prune -f` löscht die alten Images, sonst legt jeder Build ein weiteres ab.
Die installierte Web-App lädt die neue Version beim nächsten Öffnen von selbst.

## Wechselrichter umstellen

Der Wechselrichter muss als Portal-Server den Hostnamen deines Servers (Port 8899)
eingetragen haben (`wifi.server_ip`). Dieser Hostname darf **nicht** über Cloudflare
laufen (DNS only), weil Cloudflare kein rohes TCP auf 8899 durchreicht.

Die Hersteller-App übernimmt eine geänderte Portal-Adresse nicht zuverlässig. Deshalb gibt es
`tools/redirect.py`. Es läuft auf einem Rechner im selben Netz wie der Wechselrichter
(bei Master/Slave-Anlagen nur der **Master**) und braucht Python 3.9 oder neuer:

```sh
pip install -r tools/requirements.txt
python tools/redirect.py 192.168.1.50 --show                         # nur lesen
python tools/redirect.py 192.168.1.50 --server rect.example.org      # umstellen
python tools/redirect.py 192.168.1.50 --restore rect-backup-....json # zurück
```

Das Tool zeigt die aktuellen Werte, fragt vor dem Schreiben nach und sichert die alten Werte
in einer Datei `rect-backup-<Seriennummer>-<Zeit>.json`. Es schreibt ausschließlich
`wifi.server_ip`, `wifi.server_port` und `wifi.connect_to_server` und liest sie danach zurück.

Für Master/Slave-Anlagen liest `tools/slave_history.py` die gespeicherte Historie eines Slaves
zum Hochladen in ReCT; siehe Betriebshandbuch (Slave-Historie).

**Danach unbedingt:** In der Hersteller-App die Netzwerkeinstellungen des Wechselrichters
öffnen und einmal unverändert speichern (die App meldet Schreiben und Flashen). Erst dann
sind die Werte dauerhaft; sonst kehrt nach einem Neustart die alte Adresse zurück. Wenige
Minuten später meldet das Server-Log `new inverter <Seriennummer>`.

## Anlage koppeln

- Nutzer koppeln eine Anlage selbst mit der Seriennummer des Wechselrichters **und** einer
  beliebigen Batterie-Seriennummer (BMS oder Modul). Die Reihenfolge der Module ändert sich
  bei jedem Neustart, deshalb zählt jede Batterie-Seriennummer, die die Anlage je gemeldet hat.
  Die Anlage muss dafür schon mit dem Server verbunden sein.
- Selbst koppeln geht nur, solange die Anlage noch niemandem gehört. Danach geben
  Besitzer sie unter „Anlage teilen“ für weitere Konten frei (z. B. Familie), oder der Admin
  weist sie zu. So kann niemand mit gefälschten Seriennummern eine vergebene Anlage übernehmen.
- Anlagen ohne Batterie weist der Admin unter „Verwaltung“ zu.
- Eigene Registrierung: `ALLOW_REGISTRATION=true`.

## API für eigene Dashboards

Nutzer lesen die Daten ihrer Anlagen mit API-Schlüsseln, z. B. für Grafana, Home Assistant
oder Skripte. Schlüssel können nur lesen.

- Der Admin wählt unter „Verwaltung“ → „API-Zugriff“: aus (Standard), alle Nutzer, oder
  nur Nutzer, die er einzeln freischaltet.
- Nutzer erzeugen Schlüssel im Menü unter „API-Schlüssel“. Jeder Schlüssel gilt für alle
  Anlagen des Nutzers (auch später geteilte) oder für eine Auswahl, und für JSON, Prometheus
  oder beides. Der Schlüssel wird einmal angezeigt und nur als SHA-256 gespeichert.
- Nutzer und Admin sperren, entsperren und löschen Schlüssel. Wer API-Zugriff ausschaltet
  oder einem Nutzer entzieht, sperrt dessen Schlüssel sofort, ohne sie zu löschen.
- Ein Schlüssel sieht nie mehr als sein Nutzer: Wird eine Anlage vom Nutzer gelöst, fällt
  sie aus allen seinen Schlüsseln. Höchstens 20 Schlüssel pro Nutzer und 60 Anfragen pro
  Schlüssel und Minute.

```sh
curl -H "Authorization: Bearer rect_..." https://rect.example.org/api/v1/inverters
```

| Endpunkt | Inhalt |
|----------|--------|
| `GET /api/v1/inverters` | Anlagen des Schlüssels |
| `GET /api/v1/inverters/<sn>/live` | Livewerte, Geräte, Fehler, Tageswerte |
| `GET /api/v1/inverters/<sn>/day?date=YYYY-MM-DD` | 5-Minuten-Mittel eines Tages |
| `GET /api/v1/inverters/<sn>/month?month=YYYY-MM` | Tageswerte eines Monats |
| `GET /api/v1/metrics` | Prometheus-Textformat |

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

Metriken: `rect_power_watts{source=...}`, `rect_battery_soc_percent`, `rect_energy_today_wh{kind=...}`,
`rect_online`, `rect_device_*` für Master/Slave-Anlagen und `rect_fault_active{code=...}`;
jeweils mit dem Label `inverter`.

## Datenexport

Nutzer laden den gespeicherten Verlauf ihrer Anlagen unter „Datenexport“ im Menü herunter:
beliebige Anlagen, beliebiger Zeitraum, 5-Minuten-Werte, Tage oder Monate, als CSV, JSON,
Excel (XLSX), LibreOffice (ODS) oder InfluxDB Line Protocol, oder alles als eine ZIP-Datei.
Der Admin schaltet ihn unter „Verwaltung“ → „Datenexport“ frei: aus (Standard), alle Nutzer
oder nur freigeschaltete Nutzer. Details: [Benutzerhandbuch](docs/de/benutzerhandbuch.md#datenexport).

## Benachrichtigungen, Wirtschaftlichkeit und Branding

- **Benachrichtigungen:** Push-Nachrichten in die installierte App oder den Browser, auf Wunsch
  über ntfy, wenn eine Anlage offline geht, einen Fehler meldet oder die Batterie unter eine
  Schwelle fällt. Keine E-Mails.
- **Wirtschaftlichkeit:** Ersparnis, Einspeisevergütung, Autarkie und Eigenverbrauch pro Monat
  und Jahr, mit Festpreis, Zeittarif, hochgeladenen CSV-Preisen oder Börsenpreisen von aWATTar.
- **Prognose & Soll-Ertrag:** PV-Prognose für heute und morgen (Open-Meteo) mit guten Zeiten für
  große Verbraucher, dazu der erwartete Ertrag pro Monat (PVGIS) neben dem echten.
- **Batterie-Gesundheit:** Gesundheitszustand, Zyklen, Temperaturen und nächste Kalibrierung im
  Verlauf.
- **Überwachung:** Isolationswiderstand, PV-Strings, Netzspannung und Einspeisegrenze, mit der
  durch Begrenzung verlorenen Energie und Warnungen, wenn Isolation oder ein String abfallen.
- **Berichte:** Monats- und Jahresbericht, druckbar und als Benachrichtigung.
- **Branding:** Name, Farben, Logo und Fußzeile einer Instanz; Quellcode-Link und Hinweis zu RCT
  bleiben immer.

Alle diese Funktionen haben dieselben drei Modi wie die API (Standard: aus).
Details: [Benutzerhandbuch](docs/de/benutzerhandbuch.md#benachrichtigungen),
[Betriebshandbuch](docs/de/betriebshandbuch.md#verwaltung).

## Impressum und Datenschutz

Wer eine Instanz für andere betreibt, braucht in Deutschland meist ein Impressum und eine
Datenschutzerklärung. Beides trägt der Admin unter „Verwaltung“ ein: entweder als Link zu
einer externen Seite oder als HTML, das ReCT unter `/legal/imprint` bzw. `/legal/privacy`
ausliefert. Die Links stehen unten auf jeder Seite, auch vor der Anmeldung. Skripte im HTML
blockiert die Content-Security-Policy.

## Sicherheit

- Passwörter: scrypt (N=2^17, r=8, p=1) mit eigenem Salt je Passwort. Ältere Hashes werden
  beim nächsten Login neu berechnet.
- Sessions: zufälliges 256-Bit-Token, in der Datenbank nur als SHA-256; Cookie `HttpOnly`,
  `Secure`, `SameSite=Lax`.
- Fehlversuche bei Login und Koppeln werden begrenzt, Port 8899 nimmt höchstens
  10 Verbindungen pro IP an.

## HAProxy und Cloudflare

Weboberfläche unter eigenem Hostnamen, z. B. `rect.example.de`, in Cloudflare
„Proxied“, SSL-Modus „Full (strict)“ mit Origin-Zertifikat in HAProxy:

```haproxy
frontend https_in
    mode http
    bind :443 ssl crt /etc/haproxy/certs/
    use_backend rect_web if { hdr(host) -i rect.example.de }

backend rect_web
    mode http
    # The live view is a long-lived Server-Sent Events stream with a ping every 20 s.
    timeout server 60s
    server rect 127.0.0.1:8021
```

In Cloudflare für diesen Hostnamen **Rocket Loader** und **Email Address Obfuscation**
ausschalten: Sie fügen Skripte ein, die die Content-Security-Policy blockiert.

## Vorzeichen

| Wert | Bedeutung |
|------|-----------|
| `g_sync.p_ac_grid_sum_lp` | + Bezug, − Einspeisung |
| `g_sync.p_acc_lp` | + Batterie entlädt, − lädt |
| `g_sync.p_ac_load_sum_lp` + `io_board.s0_external_power` | Hausverbrauch |

## Bekannte Grenzen

- Der Server braucht eine feste öffentliche IP-Adresse (oder ein VPN): Nach allem, was bekannt ist,
  bemerkt der Wechselrichter nicht, wenn sich die Adresse hinter dem Hostnamen ändert. DynDNS
  ist deshalb nicht zuverlässig.
- Das Protokoll hat keine Authentifizierung. Wer Seriennummern kennt, kann Daten für
  eine fremde Anlage an den Server schicken.
- Fehler kommen als 128 Bit in `fault[0..3].flt`; Fehlernummer = Feld × 32 + Bit. Die
  Klartexte stammen aus der Community-Doku von
  [rctclient](https://rctclient.readthedocs.io/en/latest/inverter_faults.html), nicht vom
  Hersteller, und können je nach Firmware abweichen.

## Sprachen

Alle Texte der Weboberfläche liegen in `server/static/assets/i18n/`: eine JSON-Datei je
Sprache (`de.json`, `en.json`), dazu `index.json` mit der Liste für die Sprachauswahl.
Neue Sprache: `en.json` kopieren, z. B. als `fr.json`, übersetzen und in `index.json`
eintragen (`"fr": "Français"`). Fehlende Schlüssel fallen auf Englisch zurück. Die
Sprache wählt man unten auf jeder Seite; ohne Auswahl gilt die Browsersprache. Dort steht
auch die Version (`ReCT <hash>`): Der Server berechnet sie beim Start aus den Dateien und
hängt sie an alle Links, damit nach einem Update kein Browser, Handy oder Cloudflare-Cache
alte Dateien ausliefert.

## Tests

```sh
pip install -r server/requirements.txt
python server/tests/smoke_test.py   # Server: Frames, API, Koppeln, Sprachdateien
python server/tests/browser_test.py # Web-App im Browser (braucht server/tests/requirements.txt)
python tools/redirect_test.py       # Umstell-Tool gegen einen nachgebauten Wechselrichter
```

GitHub Actions führt alle bei jedem Push aus, baut das Docker-Image und startet es.

## Lizenz

[AGPL-3.0](LICENSE). Wer ReCT verändert und als Dienst für andere betreibt, muss den
geänderten Quelltext ebenfalls veröffentlichen. ReCT nutzt
[rctclient](https://github.com/svalouch/python-rctclient) (GPL-3.0).
