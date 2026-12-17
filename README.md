# ReCT

Freier Ersatz für das abgeschaltete Hersteller-Portal von RCT-Power-Wechselrichtern:
Der Wechselrichter verbindet sich mit deinem eigenen Server, die Weboberfläche zeigt
Livewerte und Verlauf. Installierbar als Web-App auf dem Handy.

> ReCT ist ein unabhängiges Community-Projekt und steht in keiner Verbindung zur
> RCT Power GmbH. Alle Marken gehören ihren Inhabern.

## Aufbau

Ein Container, ein Prozess, zwei Ports:

| Port | Zweck |
|------|-------|
| 8899 | Portal-Verbindung der Wechselrichter (rohes TCP, nicht über Cloudflare) |
| 8021 | Weboberfläche und API (hinter HAProxy/Cloudflare) |

Der Wechselrichter sendet seine Werte von selbst (alle ~20 s Livewerte, alle 5 min
baut er die Verbindung neu auf). ReCT schreibt nie etwas auf den Wechselrichter.

Master/Slave-Anlagen: Nur der Master verbindet sich mit ReCT, wie beim alten Portal.
Die Werte der Slaves (PV, Batterie, SOC) liefert der Master nicht von selbst; ReCT fragt
sie alle 20 s per `READ` über dieselbe Verbindung ab (`net.n_slaves`, `net.slave_data`,
`net.slave_p_total`, `net.soc_av`). Andere Befehle sendet ReCT nicht.

Gespeichert wird wenig:

- Livewerte nur im Speicher.
- 5-Minuten-Mittel (PV je String, Extern/S0, Verbrauch, Netz, Batterie, SOC), Standard 365 Tage.
- Tageswerte (Erzeugung, Verbrauch, Bezug, Einspeisung, Batterie) unbegrenzt.
- Keine Rohdaten. `wifi.*` (enthält u. a. das WLAN-Passwort) wird verworfen.

Etwa 30 KB pro Anlage und Tag, rund 10 MB pro Anlage und Jahr (SQLite im Volume `rect-data`).

## Start

```sh
cp .env.example .env      # ADMIN_PASSWORD setzen
docker compose up -d --build
docker compose logs -f rect
```

Beim ersten Start legt ReCT das Admin-Konto aus `.env` an.

## Wechselrichter umstellen

Der Wechselrichter muss als Portal-Server den Hostnamen deines Servers (Port 8899)
eingetragen haben (`wifi.server_ip`). Dieser Hostname darf **nicht** über Cloudflare
laufen (DNS only), weil Cloudflare kein rohes TCP auf 8899 durchreicht.

## Anlage koppeln

- Nutzer koppeln eine Anlage selbst mit Seriennummer von Wechselrichter **und** Batterie (BMS).
  Die Anlage muss dafür schon mit dem Server verbunden sein.
- Anlagen ohne Batterie und weitere Nutzer (z. B. Familie) weist der Admin unter
  „Verwaltung“ zu. Eine Anlage kann mehreren Nutzern gehören.
- Eigene Registrierung: `ALLOW_REGISTRATION=true`.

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

Aus Mitschnitten abgeleitet, bitte mit der Hersteller-App gegenprüfen:

| Wert | Bedeutung |
|------|-----------|
| `g_sync.p_ac_grid_sum_lp` | + Bezug, − Einspeisung |
| `g_sync.p_acc_lp` | + Batterie entlädt, − lädt |
| `g_sync.p_ac_load_sum_lp` + `io_board.s0_external_power` | Hausverbrauch |

## Bekannte Grenzen

- Das Protokoll hat keine Authentifizierung. Wer Seriennummern kennt, kann Daten für
  eine fremde Anlage an den Server schicken.
- Fehler kommen nur als Bitfelder (`fault[0..3].flt`); eine Klartext-Zuordnung fehlt noch.

## Mitschnitt (Protokollforschung)

`capture/` schneidet die Portal-Verbindung roh mit:

```sh
docker compose stop rect
docker compose --profile capture up -d capture
docker compose run --rm -v ./capture/analyze.py:/analyze.py capture python /analyze.py
```
