# ReCT-Betriebshandbuch

[English](../en/operator-guide.md) · **Deutsch** · [Benutzerhandbuch](benutzerhandbuch.md)

Dieses Handbuch ist für alle, die einen ReCT-Server betreiben: für die eigene Anlage, für
Familie und Freunde oder als öffentliche Instanz. Die Bedienung der Web-App steht im
[Benutzerhandbuch](benutzerhandbuch.md).

> ReCT ist ein unabhängiges Community-Open-Source-Projekt und steht in keiner Verbindung zur
> RCT Power GmbH. Nutzung auf eigene Gefahr. Die Autoren übernehmen – soweit gesetzlich
> zulässig – keinerlei Haftung und Gewährleistung, insbesondere nicht für Schäden an
> Wechselrichter, Batterie oder Hausinstallation. Das Umstellen des Wechselrichters schreibt
> Werte in das Gerät und geschieht allein in deiner Verantwortung.

## Inhalt

1. [Funktionsweise](#funktionsweise)
2. [Voraussetzungen](#voraussetzungen)
3. [Installation](#installation)
4. [Reverse Proxy und Cloudflare](#reverse-proxy-und-cloudflare)
5. [Wechselrichter umstellen](#wechselrichter-umstellen)
6. [Verwaltung](#verwaltung)
7. [Update](#update)
8. [Backup und Wiederherstellung](#backup-und-wiederherstellung)
9. [Fehlersuche](#fehlersuche)
10. [Screenshots für dieses Handbuch](#screenshots-für-dieses-handbuch)

## Funktionsweise

Der Wechselrichter hält eine ausgehende TCP-Verbindung zu seinem „Portal-Server“. Ursprünglich
war das das Hersteller-Portal, nach dem Umstellen ist es dein ReCT-Server.

```
Wechselrichter (Master) ──TCP 8899──▶ ReCT ◀──HTTPS── Reverse Proxy ◀── Browser / App / API
```

- Der Wechselrichter sendet seine Werte von selbst, etwa alle 20 Sekunden, und baut die
  Verbindung alle 5 Minuten neu auf. ReCT ändert nie eine Einstellung des Wechselrichters.
  Bei Master/Slave-Anlagen liest ReCT die Slave-Werte per Leseanfrage über dieselbe
  Verbindung beim Master. Auf Wunsch eines Admins liest ReCT die Logs des Wechselrichters
  für Tage ohne Daten (siehe Historie-Import unter Verwaltung).
- Ein Container, ein Prozess: Port 8899 für die Wechselrichter, Port 8021 für Web-App und API.
- Speicher: Livewerte nur im Arbeitsspeicher; 5-Minuten-Mittel (Standard 365 Tage) und
  Tageswerte (unbegrenzt) in SQLite. Rund 10 MB pro Anlage und Jahr. Rohdaten und die
  WLAN-Einstellungen des Wechselrichters (samt WLAN-Passwort) speichert ReCT nie.

## Voraussetzungen

- Ein Linux-Server mit Docker und Docker Compose, aus dem Internet erreichbar.
- **Eine feste öffentliche IP-Adresse.** DynDNS ist nicht zuverlässig: Nach allem, was bekannt
  ist, löst der Wechselrichter den Hostnamen nur beim Start oder beim Speichern seiner
  Netzwerkeinstellungen auf und wählt nach einem Wechsel weiter die alte Adresse. Ohne feste
  Adresse: das Netz des Wechselrichters per VPN mit dem Server verbinden (z. B. WireGuard
  zwischen den Routern) und die interne Adresse des Servers eintragen.
- **TCP-Port 8899 offen** ins Internet. Dorthin verbinden sich die Wechselrichter.
- **Zwei Hostnamen** (oder je einer pro Zweck):
  - einer für die Wechselrichter, z. B. `portal.example.org`, **DNS only** (ohne
    Cloudflare-Proxy); höchstens 31 Zeichen, mehr speichert der Wechselrichter nicht;
  - einer für die Web-App, z. B. `rect.example.org`, hinter einem Reverse Proxy mit TLS;
    Cloudflare-Proxy erlaubt.
- Ein Reverse Proxy mit TLS (HAProxy, nginx, Caddy, Traefik …).

## Installation

```sh
git clone https://github.com/Modding/ReCT.git
cd ReCT
cp .env.example .env
nano .env                       # ADMIN_PASSWORD setzen (mindestens 8 Zeichen)
docker compose up -d --build
docker compose logs -f rect     # zeigt "ingest on :8899, web on :8021"
```

Einstellungen in `.env`:

| Variable | Standard | Bedeutung |
|----------|----------|-----------|
| `ADMIN_USERNAME` | `admin` | Erstes Admin-Konto, beim ersten Start angelegt |
| `ADMIN_PASSWORD` | – | Dessen Passwort. **Nach dem ersten Start leeren**: Es steht im Klartext in der Datei. |
| `ALLOW_REGISTRATION` | `false` | Eigene Konten auf der Anmeldeseite erlauben |
| `COOKIE_SECURE` | `true` | Session-Cookie nur über HTTPS. `false` nur für lokale Tests über HTTP. |
| `CLIENT_IP_HEADER` | – | Header mit der Adresse des Besuchers, gesetzt vom Proxy: `CF-Connecting-IP` hinter Cloudflare, `X-Forwarded-For` hinter HAProxy/nginx. Damit sperrt die Anmeldung nach Fehlversuchen nur die Adresse des Angreifers, nicht den Benutzer für alle. Nur setzen, wenn Port 8021 ausschließlich über diesen Proxy erreichbar ist. |
| `TZ` | `Europe/Berlin` | Zeitzone für die Tage im Verlauf |
| `RETENTION_DAYS` | `365` | Tage, die 5-Minuten-Werte bleiben. Tageswerte bleiben immer. |
| `BACKUP_KEEP` | `3` | Wie viele tägliche Backups bleiben, siehe [Backup und Wiederherstellung](#backup-und-wiederherstellung). `0` schaltet sie aus. |
| `WEB_PUBLISH` | `127.0.0.1:8021` | Wo Port 8021 veröffentlicht wird. `127.0.0.1` lassen, wenn der Proxy auf demselben Host läuft. |

Firewall: TCP 8899 für alle öffnen. 8021 nicht öffnen, nur der Reverse Proxy greift darauf zu.
Auch Portscanner aus dem Internet verbinden sich mit 8899. ReCT verwirft alles, was kein
gültiger Wechselrichter-Frame ist, und nimmt höchstens 10 Verbindungen pro IP an.

Das Protokoll der Wechselrichter kennt keine Anmeldung: Jeder kann sich als beliebige
Seriennummer ausgeben. ReCT begrenzt das so:

- Werte einer Anlage kommen über eine Verbindung. Eine zweite Verbindung mit derselben
  Seriennummer von einer anderen Adresse wird abgewiesen (im Log: „second connection … refused“).
- Eine neue Anlage ist erst „angelegt“, wenn der Admin sie zuweist oder eine Anfrage bestätigt.
  Bis dahin hält ReCT sie nur im Arbeitsspeicher (höchstens 200 gleichzeitig) und speichert
  nichts von ihr. Die Daten bis zur Zuweisung holt der Historie-Import vom Wechselrichter.
  Nach einem Neustart von ReCT erscheint sie wieder, sobald sie sich neu verbindet (≤ 5 Minuten).
- Pro Adresse höchstens 3 neue Seriennummern am Tag. Angelegte Anlagen ohne Benutzer, die 30
  Tage nichts geschickt haben, vergisst ReCT mitsamt ihren Daten.
- Benutzer bekommen eine Anlage erst, wenn der Admin die Anfrage bestätigt
  (siehe [Verwaltung](#verwaltung)).

## Reverse Proxy und Cloudflare

Die Web-App braucht HTTPS: Das Session-Cookie wird nur über HTTPS gesendet. Die Live-Ansicht
ist ein dauerhafter Server-Sent-Events-Stream mit einem Lebenszeichen alle 20 Sekunden. Der
Proxy darf ihn deshalb nicht puffern und muss mindestens 60 Sekunden Leerlauf erlauben.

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

**Cloudflare** (nur für den Hostnamen der Web-App):

- Proxy-Status „Proxied“, SSL-Modus „Full (strict)“ mit Origin-Zertifikat am Proxy.
- **Rocket Loader** und **Email Address Obfuscation** ausschalten. Sie fügen Skripte ein, die
  die Content-Security-Policy von ReCT blockiert.
- Der Hostname für die Wechselrichter muss **DNS only** bleiben: Cloudflare reicht kein rohes
  TCP auf Port 8899 durch.
- `CLIENT_IP_HEADER=CF-Connecting-IP` setzen und am Proxy nur Verbindungen von
  [Cloudflare-Adressen](https://www.cloudflare.com/ips/) annehmen, sonst lässt sich der Header fälschen.

## Wechselrichter umstellen

Der Wechselrichter muss deinen Server als Portal-Server nutzen. Die Hersteller-App übernimmt
eine geänderte Adresse nicht zuverlässig, deshalb bringt ReCT ein kleines Tool dafür mit.

> **Achtung.** Das Tool schreibt drei Werte in den Wechselrichter. Lies die Werte vorher aus,
> bewahre die Backup-Datei auf und mach es nur an deiner eigenen Anlage. Nutzung auf eigene
> Gefahr.

Du brauchst einen Rechner im selben Netz wie der Wechselrichter, mit Python 3.9 oder neuer.

1. **IP-Adresse des Wechselrichters finden**, z. B. in der Geräteliste deines Routers. Bei
   Master/Slave-Anlagen nur den **Master** umstellen; die Slaves bleiben, wie sie sind.
2. **Tool installieren**, in einer Kopie des Repositorys:

   ```sh
   pip install -r tools/requirements.txt
   ```

3. **Aktuelle Werte lesen** (ändert nichts):

   ```sh
   python tools/redirect.py 192.168.1.50 --show
   ```

4. **Umstellen** auf den Hostnamen für die Wechselrichter:

   ```sh
   python tools/redirect.py 192.168.1.50 --server portal.example.org
   ```

   Das Tool zeigt alte und neue Werte und fragt nach: `JA` eingeben (`YES`, wenn es auf
   Englisch läuft; wählbar mit `--lang de` oder `--lang en`). Es sichert die alten Werte in
   `rect-backup-<Seriennummer>-<Zeit>.json`, schreibt nur `wifi.server_ip`,
   `wifi.server_port` und `wifi.connect_to_server` und liest sie zurück. Die Backup-Datei
   aufbewahren.
5. **Dauerhaft machen.** In der Hersteller-App die Netzwerkeinstellungen des Wechselrichters
   öffnen und einmal unverändert speichern; die App meldet Schreiben und Flashen. Ohne diesen
   Schritt kehrt nach dem nächsten Neustart des Wechselrichters die alte Adresse zurück.
6. **Prüfen.** Nach wenigen Minuten meldet das Server-Log `new inverter <Seriennummer>`:

   ```sh
   docker compose logs -f rect
   ```

7. **Anlage hinzufügen** in der Web-App: Entweder stellt der Besitzer mit den
   Seriennummern eine Anfrage (siehe [Benutzerhandbuch](benutzerhandbuch.md#anlage-hinzufügen))
   und der Admin bestätigt sie, oder der Admin weist sie direkt zu.

**Rückgängig machen:**

```sh
python tools/redirect.py 192.168.1.50 --restore rect-backup-<Seriennummer>-<Zeit>.json
```

Danach die Netzwerkeinstellungen in der Hersteller-App wieder speichern, wie in Schritt 5.

## Verwaltung

<img src="../images/de/admin.png" width="700" alt="Verwaltung">

Admins finden „Verwaltung“ im Menü.

**Benutzer.** Benutzer mit Passwort anlegen, Passwörter zurücksetzen, Benutzer löschen. Ein
gelöschter Benutzer verliert alle seine API-Schlüssel.

**Anfragen zum Hinzufügen.** Fügt ein Benutzer eine Anlage mit den Seriennummern hinzu,
erscheint hier eine Anfrage; das Menü zeigt die Zahl der offenen Anfragen. Zu sehen sind
Benutzer, Anlage, ob sie gerade verbunden ist, von welcher Adresse und seit wann ReCT sie kennt.
Die Seriennummern kann jeder vorgeben, der sich als Wechselrichter mit Port 8899 verbindet.
Bestätige deshalb nur Anfragen von Leuten, die du kennst und denen die Anlage gehört.

**Anlagen zuweisen.** Neben dem Benutzer eine Anlage wählen und „Zuweisen“ klicken. Das × am
Eintrag entfernt den Zugriff. Anlagen ohne Batterie lassen sich nur hier zuweisen, weil das
Selbst-Hinzufügen eine Batterie-Seriennummer braucht.

**Anlagen.** Alle angelegten Wechselrichter und alle gerade verbundenen, mit Online-Status, Zeit
der letzten Daten und den Benutzern, die sie sehen. „nicht angelegt“: verbunden, aber noch
keinem Konto zugewiesen; ReCT speichert ihre Daten erst ab der Zuweisung.

**Historie-Import.** Der Wechselrichter führt eigene Logs: 5-Minuten-Werte für etwa die
letzten ein bis drei Monate und Tageswerte deutlich weiter zurück. Den Import startet nur
ein Admin, mit „Historie importieren“ unter der Anlage. Er beginnt etwa eine Minute später,
solange der Wechselrichter verbunden ist. Antwortet der Wechselrichter nicht mehr, versucht
ReCT es nach 5 Minuten und nach einem Neuverbinden erneut, bis der Import fertig ist. Unter
jeder Anlage steht, was ergänzt wurde.

Der Import füllt nur ganze vergangene Tage ohne jede Daten, etwa aus der Zeit vor ReCT. Ein
Tag, den ReCT aufgezeichnet hat, auch nur teilweise, bleibt für den Import genau so. Den
laufenden Tag importiert ReCT nie. Als importiert gelten Tage, die ein früherer
Import geschrieben hat, und alle Tage vor der ersten Verbindung des Wechselrichters zu ReCT.
Dort ergänzt ein neuer Import fehlende Werte.

**Lücken füllen.** Fehlen in den letzten 7 Tagen 5-Minuten-Werte, etwa weil der Server oder
die Verbindung weg war (Update, Neustart, Internet-Ausfall), holt ReCT sie von selbst aus dem
5-Minuten-Log, sobald der Wechselrichter wieder verbunden ist. Dafür braucht es keinen Admin.
ReCT prüft höchstens alle 10 Minuten, ergänzt nur fehlende Werte und lässt aufgezeichnete
unverändert; auch der laufende Tag wird gefüllt, bis auf die zwei jüngsten 5-Minuten-Werte.
Was das Log nicht hat (z. B. der Wechselrichter war aus), fragt ReCT bis zum nächsten Neustart
nicht erneut an. Bei Master/Slave-Anlagen fehlen in gefüllten Lücken PV und Batterie der Slaves.

- **Uhr.** Die Logs tragen die Zeit der Uhr im Wechselrichter. ReCT liest diese Uhr alle
  5 Minuten und rechnet die Zeiten um, auch wenn sie um Stunden falsch geht; im Log des
  Servers steht `inverter clock is … h from UTC`. Ist die Uhr gar nicht gestellt, warten Import
  und Lückenfüllen. Willst du die Uhr des Wechselrichters korrigieren, importiere vorher die
  Historie: Ältere Log-Einträge behalten die alte Zeit.
- **Korrektur älterer Importe.** Versionen vor dem 23.12.2026 haben Werte aus den Logs einige
  Stunden zu spät gespeichert. ReCT verschiebt sie einmalig von selbst und schreibt vorher eine
  Kopie der Datenbank nach `data/backup/before-log-times.db`; lösche sie, wenn alles stimmt.
- Ein Log wird mit einem WRITE-Befehl gelesen, der nur einen Zeitstempel trägt, gesendet an
  eine der `logger.*_log_ts`-IDs. Das wählt aus, was gelesen wird, und ändert keine
  Einstellung. An andere IDs schickt ReCT keine WRITE-Befehle; der Code lehnt sie ab.
- Die Logs kennen nur den Wechselrichter, der antwortet. Bei Master/Slave-Anlagen fehlen in
  importierten Tagen PV und Batterie der Slaves, bis du ihre Historie hochlädst (siehe
  Slave-Historie); der Hausverbrauch ist trotzdem vollständig.
- Tages-Logs haben keine Batteriewerte, und ihre Tage richten sich nach der Uhr des
  Wechselrichters. Geht sie falsch, ist ein importierter Tag um so viel verschoben. Tage, die im
  5-Minuten-Log liegen, berechnet ReCT aus den 5-Minuten-Werten.
- Der erste Import liest einige hundert kleine Antworten, verteilt über mehrere Verbindungen.

**Slave-Historie.** Der Master reicht von seinen Slaves nur kleine Log-Antworten weiter. Über
die Portal-Verbindung kann ReCT ihre Logs deshalb nicht lesen. `tools/slave_history.py` liest
sie direkt am Slave. Es läuft einmal auf einem Rechner im selben Netz wie der Slave (Windows,
macOS oder Linux, Python 3.9 oder neuer) und braucht einige Minuten:

```sh
pip install -r tools/requirements.txt
python tools/slave_history.py 192.168.1.51
```

Es schreibt `rect-slave-history-<Seriennummer>.json`. Diese Datei lädst du mit
„Slave-Historie hochladen“ unter dem Master hoch (erscheint bei Anlagen mit Slaves; der Master
muss verbunden sein). Führe vorher den Historie-Import des Masters aus: Der Upload ergänzt den
Slave nur in importierten Tagen, nie in Tagen, die ReCT aufgezeichnet hat; dort sind die Slaves
schon enthalten.

- 5-Minuten-Werte: PV- und Batterieleistung des Slaves kommen dazu, der SOC wird der
  Mittelwert der Geräte. Tage mit nur Tageswerten bekommen die PV-Energie des Slaves.
- Jeder Slave wird pro Tag einmal ergänzt: Dieselbe Datei erneut hochladen ändert nichts. Bei
  mehreren Slaves das Werkzeug pro Slave einmal ausführen und hochladen.
- Wie der Import liest das Werkzeug Logs mit WRITE-Befehlen, die nur einen Zeitstempel tragen,
  an die `logger.*_log_ts`-IDs; es ändert keine Einstellung.

**API-Zugriff.**

| Modus | Wirkung |
|-------|---------|
| Aus (Standard) | Niemand kann Schlüssel erzeugen; vorhandene Schlüssel sind gesperrt. |
| Alle Nutzer | Jeder Nutzer kann Schlüssel erzeugen. |
| Nur freigeschaltete Nutzer | Neben jedem Benutzer erscheint „API freigeben“ bzw. „API entziehen“. |

Unter jedem Benutzer listet „API-Schlüssel“ seine Schlüssel. Dort sperrst, entsperrst oder
löschst du sie. Zugriff ausschalten oder entziehen sperrt die Schlüssel sofort, ohne sie zu
löschen.

**Datenexport.** Dieselben drei Modi wie beim API-Zugriff: aus (Standard), alle Nutzer oder
nur Nutzer, die du mit „Export freigeben“ / „Export entziehen“ freischaltest. Nutzer
exportieren nur Anlagen, die sie sehen. ReCT erstellt höchstens zwei Exporte gleichzeitig,
jeder Nutzer höchstens 10 pro 10 Minuten. Die Datei entsteht als temporäre Datei unter
`/tmp` im Container und wird dann gestreamt; ein Komplettexport einer Anlage für ein Jahr
hat wenige MB.

**Benachrichtigungen.** Dieselben drei Modi: aus (Standard), alle Nutzer oder nur Nutzer, die
du mit „Benachrichtigungen freigeben“ / „Benachrichtigungen entziehen“ freischaltest.
Push-Nachrichten brauchen keine Einrichtung: ReCT erzeugt seinen Schlüssel (VAPID) beim ersten
Start und speichert ihn in der Datenbank; ein neuer Schlüssel würde alle Geräte abmelden. Setz
`PUSH_CONTACT` in `.env` auf eine Adresse, unter der dich Push-Dienste erreichen,
`mailto:du@example.org` oder `https://example.org` (ohne Pfad). In derselben Karte stellst du den
ntfy-Server ein (nur https, z. B. `https://ntfy.sh` oder ein eigener); leer schaltet ntfy ab.
ReCT schickt Anfragen nur an die Push-Dienste von Google, Mozilla, Apple und Microsoft und an
diesen ntfy-Server.

**Wirtschaftlichkeit.** Dieselben drei Modi, „Wirtschaftlichkeit freigeben“ / „entziehen“.
Nutzer mit Zugriff tragen die Preise der Anlagen ein, die sie sehen. Für dynamische Tarife mit
Börsenpreisen holt ReCT alle 3 Stunden Day-Ahead-Preise von `api.awattar.de` /
`api.awattar.at`, nur für verwendete Quellen, bis zu ein Jahr zurück. Nach außen geht nur die
Preisanfrage, keine Daten einer Anlage.

**Prognose & Soll-Ertrag, Batterie-Gesundheit, Überwachung, Berichte.** Je dieselben drei Modi.
Für die Prognose holt ReCT stündlich die Einstrahlung von `api.open-meteo.com` und einmal pro
Anlage den Soll-Ertrag von `re.jrc.ec.europa.eu` (PVGIS), nur für Anlagen mit Standort und nur,
solange die Prognose nicht aus ist. Nach außen gehen nur der auf etwa 1 km gerundete Standort
und die Ausrichtung der PV-Felder. Open-Meteo ist für nicht-kommerzielle Nutzung frei, ohne
Key. Nur wer ReCT kommerziell betreibt, braucht einen Tarif
([open-meteo.com/en/pricing](https://open-meteo.com/en/pricing)) und trägt den Key in der
Verwaltung unter „Prognose & Soll-Ertrag“ ein oder als `OPEN_METEO_KEY` in `.env` (hat Vorrang).
Mit Key nutzt ReCT von selbst `customer-api.open-meteo.com`; der Key wird nie wieder angezeigt.
Batterie, Isolation, Netzspannung und Einspeisegrenze sendet der Wechselrichter ohnehin; ReCT
speichert davon einen Wert pro Tag (Tabelle `daily_stats`), ohne zusätzliche Abfragen am
Wechselrichter.

**Branding.** Ein Branding für die ganze Instanz: Name (Titel, Anmeldeseite, App-Name),
Fußzeile, Akzentfarbe sowie Hintergrund-, Karten- und Textfarbe für hellen und dunklen Modus.
ReCT lehnt schwer lesbare Farben ab (Kontrast nach WCAG). Aus dem Logo (PNG, JPEG oder WebP,
mindestens 128 Pixel, am besten quadratisch und ab 512 Pixel) entstehen App-Icons, Favicon und
das Logo der Anmeldeseite; ReCT kodiert jede Datei neu, ohne Metadaten, und legt sie in
`/data/brand` ab. SVG nimmt ReCT nicht an, weil es Skripte enthalten kann. Installierte Apps
zeigen neuen Namen oder neues Icon oft erst nach Neuinstallation. Der Link zum Quellcode und der
Hinweis, dass ReCT nicht mit RCT Power verbunden ist, bleiben immer sichtbar (AGPL-3.0).
Verwende Name, Logo oder Farben von RCT Power oder anderen Firmen nicht ohne Erlaubnis.

<img src="../images/de/admin-brand.png" width="600" alt="Branding">
<img src="../images/de/branded.png" width="300" alt="Beispiel einer Instanz mit Branding">

**Impressum und Datenschutz.** Für eine Instanz, die andere nutzen, sind in Deutschland meist
beide nötig. Trag einen Link zu einer externen Seite ein oder den Text als HTML; ReCT liefert
ihn dann unter `/legal/imprint` und `/legal/privacy` aus. Ein Link hat Vorrang vor HTML;
beides leer blendet den Eintrag aus. Die Links stehen unten auf jeder Seite, auch vor der
Anmeldung. ReCT behält vom HTML nur Textauszeichnung (Überschriften, Absätze, Listen,
Tabellen, Hervorhebungen, Links auf http(s), mailto und tel); Skripte, Stile, Formulare,
Bilder und Attribute fallen weg.

**Selbstregistrierung.** Mit `ALLOW_REGISTRATION=true` legen Leute ihr Konto selbst an. Sie
sehen nur Anlagen, die der Admin ihnen nach einer Anfrage freigibt. Neue Konten sind auf 5 pro
Stunde und Adresse begrenzt (ohne `CLIENT_IP_HEADER`: 5 pro Stunde insgesamt).

## Update

```sh
cd ReCT && git pull --ff-only && docker compose up -d --build && docker image prune -f
```

Änderungen an der Datenbank passieren beim Start automatisch. `docker image prune -f` löscht
alte Images. Browser und installierte Apps laden die neue Version selbst; der Versionscode
unten auf jeder Seite zeigt, was läuft.

## Backup und Wiederherstellung

Alle Daten liegen im Ordner `data` neben der `docker-compose.yml` (im Container: `/data`): die
Datenbank `rect.db`, die Backups in `backup` und das Logo in `brand`. Der Ordner gehört dem
Benutzer, unter dem ReCT läuft (10001); zum Lesen auf dem Host brauchst du `sudo`. Git
ignoriert ihn.

**Umstieg von einer älteren Version** mit dem Docker-Volume `rect-data`: Der erste Start nach
dem Update kopiert dessen Daten nach `data`. Das Volume bleibt als Sicherheit unverändert
liegen und wird danach nicht mehr benutzt.

**Automatisches Backup.** Einmal am Tag ab 2 Uhr schreibt ReCT im laufenden Betrieb eine
vollständige, geprüfte Kopie der Datenbank nach `data/backup/rect-JJJJ-MM-TT.db` und behält
die neuesten drei (`BACKUP_KEEP`). Die Kopien liegen auf derselben Platte wie die Datenbank: Sie
helfen bei einer kaputten Datenbank oder einem misslungenen Update, nicht bei einer
defekten Festplatte. Kopiere sie deshalb regelmäßig auf einen anderen Rechner:

```sh
sudo rsync -a data/backup/ user@anderer-host:rect-backup/
```

**Sofort sichern**, z. B. vor einem Update (ersetzt das Backup von heute):

```sh
docker compose exec rect python -m rect.backup
```

Das Logo aus dem [Branding](#verwaltung) liegt nicht in der Datenbank, sondern in `data/brand`.

**Wiederherstellen:**

```sh
docker compose stop rect
sudo rm -f data/rect.db-wal data/rect.db-shm
sudo cp data/backup/rect-2026-01-01.db data/rect.db
docker compose up -d
```

Die alten Journal-Dateien (`-wal`, `-shm`) müssen mit der alten Datenbank weg, sonst wendet
SQLite sie auf die wiederhergestellte Datei an.

Das Backup enthält Passwort-Hashes, die Hashes der API-Schlüssel und den Verlauf aller
Anlagen. Bewahre es auf wie andere personenbezogene Daten.

## Fehlersuche

**Läuft der Server?** `/health` antwortet ohne Anmeldung mit `ok` (503, wenn der Server
stillsteht), auch für externe Überwachung. Docker prüft das alle 30 Sekunden;
`docker compose ps` zeigt `healthy`. Hängt der Server länger als 5 Minuten, beendet er sich
und Docker startet ihn neu; im Log steht dann, wo er hing.

**Der Wechselrichter verbindet sich nicht.**

- `docker compose logs -f rect` zeigt keine Zeile `new inverter`.
- Einstellungen lesen mit `python tools/redirect.py <IP> --show`: Steht dein Hostname drin,
  Port 8899, Verbindung an?
- Hast du danach die Netzwerkeinstellungen in der Hersteller-App gespeichert?
- Zeigt der Hostname auf deinen Server, und ist er DNS only?
- Hat sich die öffentliche IP-Adresse des Servers geändert? Der Wechselrichter nutzt die alte,
  bis er neu startet oder seine Netzwerkeinstellungen neu gespeichert werden; siehe
  [Voraussetzungen](#voraussetzungen).
- Ist TCP 8899 offen? Von außen: `nc -vz portal.example.org 8899`.

**Die Live-Ansicht bleibt bei „Warte auf Daten …“ oder friert ein.** Der Proxy puffert den
Event-Stream oder schließt ihn zu früh. Pufferung aus, Timeout auf mindestens 60 Sekunden;
siehe [Reverse Proxy](#reverse-proxy-und-cloudflare).

**Die Seite bleibt hinter Cloudflare leer.** Rocket Loader oder Email Address Obfuscation ist an.

**Anmelden klappt trotz richtigem Passwort nicht.** Über reines HTTP sendet der Browser das
sichere Cookie nicht. HTTPS nutzen, oder für einen lokalen Test `COOKIE_SECURE=false`.

**Werte sehen falsch aus.** Mit dem Tab „Details“ vergleichen: Er zeigt die Rohwerte des
Wechselrichters. Vorzeichen: Netz + Bezug / − Einspeisung, Batterie + Entladung / − Ladung.

## Screenshots für dieses Handbuch

Die Bilder entstehen aus einer Demo-Instanz mit erfundenen Daten, nie aus einer echten Anlage:

```sh
pip install -r server/requirements.txt -r docs/requirements.txt
python -m playwright install chromium
python docs/screenshots.py            # oder: python docs/screenshots.py --chrome
```

Das Skript startet ReCT mit einer temporären Datenbank, simuliert einen Wechselrichter,
meldet sich per Playwright an und speichert die Bilder in `docs/images/de` und
`docs/images/en`.
