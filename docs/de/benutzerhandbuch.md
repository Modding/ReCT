# ReCT-Benutzerhandbuch

[English](../en/user-guide.md) · **Deutsch** · [Betriebshandbuch](betriebshandbuch.md)

ReCT zeigt Livewerte und Verlauf deiner RCT-Power-Anlage im Browser und als App auf dem Handy.
Dieses Handbuch ist für alle, die eine ReCT-Instanz nutzen. Server einrichten und
Wechselrichter umstellen stehen im [Betriebshandbuch](betriebshandbuch.md).

> ReCT ist ein unabhängiges Community-Open-Source-Projekt und steht in keiner Verbindung zur
> RCT Power GmbH. Nutzung auf eigene Gefahr, ohne jede Haftung oder Gewährleistung.

Alle Screenshots zeigen eine Demo-Anlage mit erfundenen Werten.

## Inhalt

1. [Anmelden](#anmelden)
2. [Als App installieren](#als-app-installieren)
3. [Live-Ansicht](#live-ansicht)
4. [Verlauf](#verlauf)
5. [Details](#details)
6. [Menü](#menü)
7. [Anlage hinzufügen](#anlage-hinzufügen)
8. [Anlage teilen](#anlage-teilen)
9. [API-Schlüssel](#api-schlüssel)
10. [Datenexport](#datenexport)
11. [Fragen und Probleme](#fragen-und-probleme)

## Anmelden

<img src="../images/de/login.png" width="300" alt="Anmeldeseite">

Melde dich mit Benutzername und Passwort an, die du vom Betreiber der Instanz bekommen hast.
Wenn der Betreiber es erlaubt, legst du dein Konto unter „Neues Konto erstellen“ selbst an.

Unten auf jeder Seite:

- **Sprache:** Deutsch oder Englisch. Ohne Auswahl gilt die Sprache des Browsers. Die Wahl
  wird im Browser gespeichert; auf einem anderen Gerät stellst du sie erneut ein.
- **Version:** „ReCT“ und ein Code. Er ändert sich mit jedem Update und führt zum Quellcode.
- **Impressum und Datenschutz**, wenn der Betreiber sie eingetragen hat.

## Als App installieren

ReCT ist eine Web-App: Du installierst sie aus dem Browser, ohne App-Store.

- **Android (Chrome):** ReCT öffnen, Menü ⋮ antippen, dann „App installieren“ oder
  „Zum Startbildschirm hinzufügen“.
- **iPhone und iPad (Safari):** ReCT öffnen, „Teilen“ antippen, dann „Zum Home-Bildschirm“.
- **Computer (Chrome oder Edge):** Installieren-Symbol rechts in der Adressleiste anklicken.

Nach einem Update lädt die App die neue Version beim nächsten Öffnen.

## Live-Ansicht

<img src="../images/de/live.png" width="300" alt="Live-Ansicht">

Die Live-Ansicht aktualisiert sich selbst, etwa alle 20 Sekunden.

**Energiefluss.** Vier Kreise: Erzeugung (Solarmodul), Haus, Netz und Batterie. Die Zahl
unter jedem Kreis ist die Leistung in kW. Wandernde Punkte zeigen, wohin Energie fließt, z. B.
von den Solarmodulen in die Batterie. Der Batteriekreis zeigt zusätzlich den Ladestand (SOC)
in Prozent.

**Statuszeilen.** Je eine Zeile für Erzeugung, Verbrauch, Netz und Batterie:

| Zeile | Anzeige |
|-------|---------|
| Erzeugung | PRODUZIERT / KEINE |
| Verbrauch | UNABHÄNGIG (ohne Netz) / TEILWEISE NETZ / NETZBEZUG |
| Netz | UNABHÄNGIG (ausgeglichen) / BEZUG / EINSPEISUNG |
| Batterie | LADUNG / ENTLADUNG / STANDBY |
| Extern (S0) | AKTIV / KEINE; nur mit externem Erzeuger am S0-Eingang |

„Stand: vor …“ zeigt das Alter der letzten Werte.

**Geräte.** Nur bei Anlagen mit Master und Slave: PV-Leistung, Batterieleistung und SOC je
Gerät. ↑ heißt, die Batterie lädt, ↓ sie entlädt. Die PV-Leistung eines Slaves meldet der
Master nicht; ReCT schätzt sie als AC-Leistung des Slaves minus seiner Batterieleistung. Der
Wert liegt dadurch einige Prozent zu niedrig.

**Heute.** Energie des laufenden Tages in kWh: Erzeugung, Verbrauch, Netzbezug, Einspeisung,
Batterie geladen und entladen, dazu die Autarkie (Anteil des Verbrauchs, der nicht aus dem
Netz kam).

**Hinweisbalken.**

- *Offline:* Der Wechselrichter hat seit über 10 Minuten keine Daten geschickt. Prüfe, ob er
  eingeschaltet ist und Internet hat.
- *Fehler:* Der Wechselrichter meldet einen Fehler, z. B. „Fehler 67: Fehlerstrom (RCD)
  > 300 mA“. Die Texte stammen aus der Community-Doku, nicht vom Hersteller, und können je nach
  Firmware abweichen. Bleibt ein Fehler bestehen, frag eine Elektrofachkraft.

Auf dem Computer ist dieselbe Ansicht breiter:

<img src="../images/de/live-desktop.png" width="600" alt="Live-Ansicht am Computer">

## Verlauf

<img src="../images/de/history.png" width="300" alt="Verlauf">

**Tag.** Wähle den Tag mit den Pfeilen oder dem Datumsfeld. Das Diagramm zeigt
5-Minuten-Mittel in kW: Erzeugung, Verbrauch, Netz und Batterie; mit externem Erzeuger auch
„Extern“. Die gepunktete Linie ist der SOC mit eigener Skala rechts.

- Netz: über null Bezug, unter null Einspeisung.
- Batterie: über null Entladung, unter null Ladung.
- Lücken bedeuten, dass die Anlage offline war.

**Monat.** Balken je Tag für Erzeugung und Verbrauch, darunter die Summen des Monats.

Wie lange die 5-Minuten-Werte bleiben, legt der Betreiber fest (Standard 365 Tage).
Tageswerte bleiben unbegrenzt.

## Details

<img src="../images/de/details.png" width="300" alt="Details">

Alle Rohwerte, die der Wechselrichter sendet, mit Einheit und Alter, z. B. Batteriespannung,
Temperaturen oder Spannung je Phase. Ins Filterfeld tippen, um zu suchen. Die Seite ist für
die Fehlersuche gedacht; für den Alltag brauchst du sie nicht.

## Menü

<img src="../images/de/menu.png" width="300" alt="Menü">

Das Menü ☰ oben rechts führt zur Live-Ansicht, zu „Anlage hinzufügen“ und „Anlage teilen“,
„Passwort ändern“, „API-Schlüssel“ (falls freigeschaltet) und zur „Verwaltung“ (nur Admins).
Bei mehreren Anlagen wechselst du oben links über den Namen.

## Anlage hinzufügen

<img src="../images/de/pair.png" width="300" alt="Anlage hinzufügen">

Um deine Anlage deinem Konto hinzuzufügen, brauchst du zwei Nummern:

1. die **Seriennummer des Wechselrichters** (auf dem Typenschild oder in den Geräteinfos der
   Hersteller-App; bei Master und Slave: die des Masters),
2. **eine beliebige Batterie-Seriennummer**: vom Batteriemanagement (BMS) oder von einem
   Batteriemodul.

Voraussetzungen:

- Die Anlage schickt ihre Daten schon an diesen ReCT-Server. Das Umstellen erledigt der
  Betreiber, siehe [Betriebshandbuch](betriebshandbuch.md#wechselrichter-umstellen).
- Du kannst nur eine Anlage hinzufügen, die noch niemand hinzugefügt hat. Gehört sie schon
  jemandem, bitte diese Person, sie mit dir zu teilen, oder frag den Admin.
- Nach fünf Fehlversuchen musst du 15 Minuten warten.

## Anlage teilen

<img src="../images/de/share.png" width="300" alt="Anlage teilen">

Wer eine Anlage sieht, kann weiteren Konten Zugriff geben, z. B. der Familie. Die andere
Person braucht ein eigenes ReCT-Konto. Benutzernamen eingeben und „Teilen“ wählen. Die Liste
zeigt, wer die Anlage schon sieht. Entfernen kann den Zugriff nur der Admin.

## API-Schlüssel

<img src="../images/de/keys.png" width="300" alt="API-Schlüssel">

Mit einem API-Schlüssel lesen eigene Programme die Daten deiner Anlagen: Home Assistant,
Grafana oder ein Skript. Schlüssel können nur lesen, nie etwas ändern. Der Menüpunkt
erscheint nur, wenn der Betreiber API-Zugriff für dein Konto freigegeben hat.

**Schlüssel erzeugen:**

1. Namen eingeben, z. B. „Grafana“.
2. „Alle meine Anlagen“ wählen (gilt auch für später mit dir geteilte) oder einzelne Anlagen.
3. Nutzung wählen: JSON-API, Prometheus oder beides.
4. „Schlüssel erzeugen“ wählen und den Schlüssel sofort kopieren. Er erscheint nur dieses
   eine Mal.

<img src="../images/de/keys-created.png" width="300" alt="Neuer API-Schlüssel">

**Sperren oder löschen.** „Sperren“ blockiert einen Schlüssel, bis du ihn entsperrst.
„Löschen“ entfernt ihn endgültig. Ist ein Schlüssel in falsche Hände geraten, tu sofort eins
von beidem. Auch der Admin kann deine Schlüssel sperren und löschen.

**Nutzen.** Den Schlüssel im Header `Authorization: Bearer <Schlüssel>` mitschicken.
`rect.example.org` durch die Adresse deiner ReCT-Instanz ersetzen, `<sn>` durch die
Seriennummer der Anlage.

```sh
curl -H "Authorization: Bearer rect_..." https://rect.example.org/api/v1/inverters
curl -H "Authorization: Bearer rect_..." https://rect.example.org/api/v1/inverters/<sn>/live
```

| Endpunkt | Inhalt |
|----------|--------|
| `GET /api/v1/inverters` | Anlagen des Schlüssels |
| `GET /api/v1/inverters/<sn>/live` | Livewerte, Geräte, Fehler, Tageswerte |
| `GET /api/v1/inverters/<sn>/day?date=YYYY-MM-DD` | 5-Minuten-Mittel eines Tages |
| `GET /api/v1/inverters/<sn>/month?month=YYYY-MM` | Tageswerte eines Monats |
| `GET /api/v1/metrics` | Prometheus-Textformat |

Leistung in W, Energie in Wh. Netz: + Bezug, − Einspeisung. Batterie: + Entladung,
− Ladung. Höchstens 60 Anfragen pro Minute und Schlüssel; neue Werte kommen etwa alle
20 Sekunden.

**Home Assistant** (`configuration.yaml`, Schlüssel mit JSON):

```yaml
rest:
  - resource: https://rect.example.org/api/v1/inverters/<sn>/live
    headers:
      Authorization: !secret rect_api_key   # in secrets.yaml: rect_api_key: "Bearer rect_..."
    scan_interval: 30
    sensor:
      - name: "PV-Leistung"
        value_template: "{{ value_json.power.pv }}"
        unit_of_measurement: "W"
        device_class: power
      - name: "Batterie-SOC"
        value_template: "{{ value_json.power.soc }}"
        unit_of_measurement: "%"
        device_class: battery
      - name: "Netzleistung"
        value_template: "{{ value_json.power.grid }}"
        unit_of_measurement: "W"
        device_class: power
```

**Prometheus und Grafana** (Schlüssel mit Prometheus):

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

Metriken: `rect_power_watts{source="pv|pv1|pv2|pv_slave|ext|house|grid|battery"}`,
`rect_battery_soc_percent`, `rect_energy_today_wh{kind=...}`, `rect_online`,
`rect_last_seen_timestamp_seconds`, `rect_device_pv_watts`, `rect_device_battery_watts`,
`rect_device_soc_percent`, `rect_faults_active` und `rect_fault_active{code=...}`. Alle haben
das Label `inverter`. In Grafana den Prometheus-Server als Datenquelle hinzufügen.

## Datenexport

<img src="../images/de/export.png" width="300" alt="Datenexport">

Unter „Datenexport“ im Menü lädst du die gespeicherten Werte deiner Anlagen herunter, z. B.
für eigene Auswertungen in Excel, LibreOffice, Python oder InfluxDB. Der Menüpunkt erscheint
nur, wenn der Betreiber den Export für dein Konto freigibt.

1. **Anlagen:** „Alle meine Anlagen“ oder einzelne Anlagen.
2. **Zeitraum:** Schnellwahl (heute, dieser Monat, dieses Jahr, alles) oder eigene Daten.
3. **Auflösung:**
   - *5 Minuten:* mittlere Leistung pro 5 Minuten in W, Batterieladung in Prozent.
   - *Tage* und *Monate:* Energie in Wh.
   - *Alles als ZIP:* alle drei Auflösungen plus `info.json` mit Anlagen und Einheiten.
4. **Format:**

| Format | Für |
|--------|-----|
| CSV | Excel, LibreOffice, Python. „Semikolon, Dezimalkomma“ öffnet sich direkt im deutschen Excel; „Komma, Dezimalpunkt“ passt für englisches Excel und Skripte. |
| JSON | Eigene Programme. |
| Excel (XLSX) | Excel; ein Blatt pro Anlage, echte Datums- und Zahlenwerte. |
| LibreOffice (ODS) | LibreOffice Calc; ein Blatt pro Anlage. |
| InfluxDB Line Protocol | `influx write --precision s -b <bucket> -f <datei>`; Measurement `rect`, Tags `inverter` und `resolution`. |

„Komplettexport herunterladen“ speichert alle deine Anlagen, den ganzen Zeitraum und alle
Auflösungen in einer ZIP-Datei, im oben gewählten Format.

Spalten: `pv1_w`, `pv2_w` (PV-Strings des Masters), `pv_slave_w` (geschätzt, siehe Geräte), `ext_w` (externe
Erzeugung), `house_w`, `grid_import_w` (Bezug), `grid_export_w` (Einspeisung),
`battery_charge_w`, `battery_discharge_w`, `soc_percent`; für Tage und Monate dasselbe mit
`_wh`. Zeiten sind Ortszeit, in CSV und JSON mit UTC-Versatz, z. B.
`2026-12-18T14:05:00+01:00`. Eine 5-Minuten-Zeile steht für die 5 Minuten ab dieser Zeit.

5-Minuten-Werte bleiben standardmäßig ein Jahr gespeichert, Tageswerte dauerhaft. Exportiere
regelmäßig, wenn du die genauen Werte behalten willst. Höchstens 10 Exporte pro 10 Minuten.

## Fragen und Probleme

**Die Anlage zeigt „offline“.** Der Wechselrichter hat seit über 10 Minuten nichts
geschickt. Strom und Internet des Wechselrichters prüfen. Bleibt er offline, gib dem
Betreiber Bescheid.

**Die Werte weichen von der Hersteller-App ab.** Kleine Unterschiede sind normal: Der Verlauf
zeigt 5-Minuten-Mittel, und ReCT rundet. Bei Master und Slave zählt ReCT beide Geräte zusammen.

**Die App zeigt noch eine alte Version.** App ganz schließen und neu öffnen. Die Version unten
auf der Seite zeigt, was gerade läuft.

**Passwort vergessen.** Der Admin setzt ein neues. Ändere es danach unter „Passwort ändern“.

**„Zu viele Fehlversuche“.** 5 Minuten warten (Anmelden) bzw. 15 Minuten (Anlage hinzufügen).
