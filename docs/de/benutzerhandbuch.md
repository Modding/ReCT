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
11. [Benachrichtigungen](#benachrichtigungen)
12. [Wirtschaftlichkeit](#wirtschaftlichkeit)
13. [Prognose und Soll-Ertrag](#prognose-und-soll-ertrag)
14. [Batterie-Gesundheit](#batterie-gesundheit)
15. [Überwachung](#überwachung)
16. [Berichte](#berichte)
17. [Fragen und Probleme](#fragen-und-probleme)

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
Gerät. ↑ heißt, die Batterie lädt, ↓ sie entlädt. Die PV-Leistung eines Slaves fragt ReCT
über den Master beim Slave ab. Fehlt diese Antwort, schätzt ReCT sie als AC-Leistung des
Slaves minus seiner Batterieleistung; dieser Wert liegt einige Prozent zu niedrig.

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
- Lücken bedeuten, dass die Anlage offline war. Ganze Tage ohne Daten kann ein Admin aus den
  Logs des Wechselrichters füllen; bei Master/Slave-Anlagen fehlen dort PV und Batterie der
  Slaves.

**Monat.** Balken je Tag für Erzeugung und Verbrauch, darunter die Summen des Monats.
Ein Klick auf einen Tag öffnet ihn oben.

**Jahr.** Dasselbe je Monat. Ein Strich über dem Balken zeigt die Erzeugung im gleichen Monat des
Vorjahrs. Ein Klick auf einen Monat öffnet ihn.

**Alle Jahre.** Ein Balkenpaar je Jahr mit den Summen seit dem ersten Tag. Ein Klick auf ein Jahr
öffnet es.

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

Mit den Nummern stellst du eine **Anfrage**. Der Admin bestätigt sie, danach siehst du die
Anlage. Bis dahin steht sie unter „Offene Anfragen“; dort kannst du sie auch zurückziehen.
Der Grund: Die Seriennummern kann jeder vorgeben, der sich als Wechselrichter mit dem Server
verbindet. Ist dein Konto ein Admin-Konto, wird die Anlage sofort hinzugefügt.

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

Spalten: `pv1_w`, `pv2_w` (PV-Strings des Masters), `pv_slave_w` (PV der Slaves, siehe Geräte), `ext_w` (externe
Erzeugung), `house_w`, `grid_import_w` (Bezug), `grid_export_w` (Einspeisung),
`battery_charge_w`, `battery_discharge_w`, `soc_percent`; für Tage und Monate dasselbe mit
`_wh`. Zeiten sind Ortszeit, in CSV und JSON mit UTC-Versatz, z. B.
`2026-12-18T14:05:00+01:00`. Eine 5-Minuten-Zeile steht für die 5 Minuten ab dieser Zeit.

5-Minuten-Werte bleiben standardmäßig ein Jahr gespeichert, Tageswerte dauerhaft. Exportiere
regelmäßig, wenn du die genauen Werte behalten willst. Höchstens 10 Exporte pro 10 Minuten.

## Benachrichtigungen

<img src="../images/de/notify.png" width="300" alt="Benachrichtigungen">

Unter „Benachrichtigungen“ im Menü meldet ReCT, wenn mit deinen Anlagen etwas nicht stimmt.
Der Menüpunkt erscheint nur, wenn der Betreiber Benachrichtigungen für dein Konto erlaubt.
E-Mails gibt es nicht; Nachrichten kommen als Push im Browser oder in der installierten App
an, auf Wunsch zusätzlich über [ntfy](https://ntfy.sh).

1. **Dieses Gerät:** „Für dieses Gerät einschalten“ fragt nach der Erlaubnis und meldet den
   Browser an. Mach das auf jedem Handy oder Rechner, der Nachrichten bekommen soll. Auf
   iPhone und iPad geht das nur in der installierten App (ab iOS 16.4), nicht in Safari selbst.
2. **Benachrichtige mich, wenn …**
   - *die Anlage keine Daten sendet seit* 15 Minuten bis 6 Stunden; eine weitere Nachricht,
     sobald sie wieder sendet,
   - *der Wechselrichter einen neuen Fehler meldet*; eine weitere Nachricht, wenn alle Fehler
     behoben sind,
   - *die Batterie fällt unter* 5 bis 30 %; die nächste Nachricht erst, wenn sie zwischendurch
     wieder 5 % darüber lag,
   - *der Isolationswiderstand niedrig ist* und *ein PV-String deutlich weniger liefert*
     (siehe [Überwachung](#überwachung)),
   - *Monatsbericht* und *Jahresbericht* (siehe [Berichte](#berichte)).

   Jede Benachrichtigung schaltest du einzeln ein und aus. Warnungen und Berichte lassen sich nur
   einschalten, wenn der Betreiber Überwachung bzw. Berichte für dein Konto freigibt; sonst ist
   der Schalter ausgegraut.
3. **ntfy-Topic (optional):** Nachrichten gehen zusätzlich an dieses Topic auf dem ntfy-Server,
   den der Betreiber eingestellt hat. Installiere die ntfy-App und abonniere dasselbe Topic.
   Wer das Topic kennt, kann mitlesen. Es braucht deshalb mindestens 16 Zeichen;
   „Zufälliges Topic“ erzeugt einen passenden Namen.
4. **Test:** schickt eine Testnachricht an alle deine Geräte und dein ntfy-Topic.

Die Regeln gelten für alle Anlagen, die du siehst, auch geteilte. ReCT prüft einmal pro Minute.

## Wirtschaftlichkeit

<img src="../images/de/economics.png" width="300" alt="Wirtschaftlichkeit">

Unter „Wirtschaftlichkeit“ im Menü rechnet ReCT die Energie der gewählten Anlage in Geld um.
Der Menüpunkt erscheint nur, wenn der Betreiber das für dein Konto erlaubt.

**Kennzahlen** für einen Monat oder ein Jahr (Buttons „Monat“ und „Jahr“, Pfeile zum Wechseln):

| Kennzahl | Berechnung |
|----------|------------|
| Ersparnis | selbst verbrauchte Energie (Verbrauch − Netzbezug) × Bezugspreis |
| Einspeisevergütung | Einspeisung × Einspeisepreis |
| Nutzen gesamt | Ersparnis + Einspeisevergütung |
| Netzkosten | Netzbezug × Bezugspreis |
| Autarkie | Anteil des Verbrauchs, der nicht aus dem Netz kommt |
| Eigenverbrauch | Anteil der Erzeugung, der vor Ort genutzt wird (Haus oder Batterie) |

Darunter der gleiche Zeitraum im Vorjahr und eine Tabelle pro Tag oder Monat (Energie in kWh).
ReCT rechnet alle 5 Minuten mit dem Preis, der in diesem Moment gilt. Tage, deren
5-Minuten-Werte schon gelöscht sind (standardmäßig älter als ein Jahr), rechnet ReCT mit den
Tageswerten und dem mittleren Preis des Tages; sie sind mit * markiert.

**Strompreise** gehören zur Anlage: Alle, die sie sehen, sehen dieselben Preise und können sie
ändern. Trag je einen Preis für Netzbezug und Einspeisung ein. Jeder gilt ab seinem Tag bis zum
nächsten Preis derselben Art. Ändert sich dein Tarif, füge einen neuen Preis mit dem neuen
Datum hinzu, statt den alten zu ändern; vergangene Monate behalten ihren alten Preis.

| Art | Verwendung |
|-----|------------|
| Festpreis | Ein Preis in ct/kWh, z. B. 34,90. |
| Zeittarif | Bis zu drei Zeitfenster mit eigenem Preis, z. B. 22:00–06:00 zu 27,50; außerhalb gilt der andere Preis. Fenster dürfen über Mitternacht gehen. |
| Dynamischer Tarif, Börsenpreis | Day-Ahead-Preis für Deutschland oder Österreich von aWATTar, dazu Aufschlag deines Anbieters und MwSt.: (Preis + Aufschlag) × (1 + MwSt.). ReCT holt die Preise selbst, bis zu ein Jahr zurück. |
| Dynamischer Tarif, hochgeladene CSV | Eigene Preise pro Stunde oder Viertelstunde, z. B. aus der Rechnung deines Anbieters. |

CSV für hochgeladene Preise: eine Zeile pro Intervall, Zeit und Preis in ct/kWh, getrennt durch
Semikolon (Dezimalkomma erlaubt) oder Komma (Dezimalpunkt). Eine Kopfzeile wird übersprungen.

```
zeit;preis
2026-12-01T00:00;31,25
2026-12-01T01:00;29,80
```

Zeiten ohne Zeitzone gelten als Ortszeit. Jeder Preis gilt bis zur nächsten Zeile. Ein neuer
Upload ersetzt die Preise in seinem Zeitraum. Fehlt für einen Moment ein Preis, zeigt ReCT
keinen Betrag statt eines falschen.

## Prognose und Soll-Ertrag

<img src="../images/de/forecast.png" width="300" alt="Prognose und Soll-Ertrag">

Unter „Prognose & Soll“ im Menü zeigt ReCT, was die Anlage heute und morgen erzeugen sollte und
was sie in einem typischen Jahr pro Monat erzeugen sollte. Der Menüpunkt erscheint nur, wenn
der Betreiber das für dein Konto erlaubt.

**Standort und PV-Felder** trägst du einmal unten auf der Seite ein: Breiten- und Längengrad
(„Meinen Standort verwenden“ übernimmt die Position des Geräts) und pro Dachseite ein Feld mit
kWp, Neigung und Ausrichtung (180 = Süd, 90 = Ost, 270 = West). Systemverluste: 14 % passen für
die meisten Anlagen. Alle, die die Anlage sehen, sehen und ändern dieselben Angaben.

An [Open-Meteo](https://open-meteo.com) und [PVGIS](https://re.jrc.ec.europa.eu/pvg_tools/)
gehen nur der auf etwa 1 km gerundete Standort und die Ausrichtung der Felder, keine Daten der
Anlage.

- **PV-Prognose:** erwartete Leistung pro Stunde für heute und morgen, dazu die tatsächliche
  Erzeugung und dein üblicher Verbrauch der letzten zwei Wochen. ReCT holt die Prognose
  stündlich.
- **Gute Zeiten für große Verbraucher:** Stunden, in denen die Prognose mindestens 1 kW über
  deinem üblichen Verbrauch liegt. Dann lohnen sich Waschmaschine, Spülmaschine oder das
  Laden des Autos.
- **Genauigkeit:** wie viel Prozent der Prognose die Anlage in den letzten Tagen tatsächlich
  erzeugt hat. Liegt der Wert dauerhaft weit unter 100 %, stimmen die Angaben zu den Feldern
  nicht oder es gibt Verschattung.
- **Soll-Ertrag:** erwarteter Ertrag eines typischen Jahres pro Monat aus PVGIS
  (Europäische Kommission), daneben der echte Ertrag. Einzelne Monate schwanken mit dem Wetter;
  liegt die Anlage über viele Monate deutlich darunter, lohnt ein Blick auf Verschattung,
  Schmutz oder Module.

## Batterie-Gesundheit

<img src="../images/de/battery.png" width="300" alt="Batterie-Gesundheit">

Unter „Batterie-Gesundheit“ im Menü zeigt ReCT, wie es der Batterie am Master geht, so wie ihr
Batteriemanagement es meldet: Gesundheitszustand (SOH), Zyklen, Kapazität, Temperatur, nächste
Kalibrierung und die insgesamt entladene Energie. Darunter der Verlauf von Gesundheitszustand
und Temperatur pro Tag und die Zyklen pro Monat. Der Verlauf beginnt mit dem Update auf diese
Version und füllt sich von Tag zu Tag. Nach zwei Monaten schätzt ReCT, um wie viele
Prozentpunkte der Gesundheitszustand pro Jahr fällt.

## Überwachung

<img src="../images/de/monitoring.png" width="300" alt="Überwachung">

Unter „Überwachung“ im Menü stehen die letzten 90 Tage:

- **Isolationswiderstand:** der niedrigste Wert pro Tag zwischen PV-Modulen und Erde, dazu die
  Grenze, ab der der Wechselrichter abschaltet. Niedrige Werte morgens nach Regen sind normal.
  Fällt der Wert über Wochen, deutet das auf Feuchtigkeit oder ein beschädigtes Kabel hin, bevor
  der Wechselrichter abschaltet.
- **PV-Strings:** Ertrag der beiden Eingänge des Masters pro Tag. Erscheint nur, wenn beide
  Eingänge belegt sind.
- **Netzspannung und Einspeisegrenze:** höchste Phasenspannung pro Tag, die Zeit bei 253 V oder
  mehr und die Zeit an der Einspeisegrenze. In beiden Fällen regelt der Wechselrichter ab. Mit
  Prognose schätzt ReCT, wie viel Energie dabei verloren ging. Das hilft im Gespräch mit dem
  Netzbetreiber, wenn die Spannung oft zu hoch ist.

Unter [Benachrichtigungen](#benachrichtigungen) lassen sich zwei Warnungen einzeln einschalten.
ReCT prüft einmal am Tag den Vortag und meldet, wenn der Isolationswiderstand unter die Hälfte
seines üblichen Werts fällt (oder unter das Doppelte der Grenze) und wenn ein String weniger als
70 % seines üblichen Anteils liefert. ReCT vergleicht dafür mit den 30 Tagen davor.

## Berichte

<img src="../images/de/report.png" width="300" alt="Bericht">

Unter „Berichte“ im Menü steht ein Bericht für einen Monat oder ein Jahr: Erzeugung, Verbrauch,
Netzbezug, Einspeisung, Autarkie, Eigenverbrauch, Vergleich mit dem Vorjahr und dem Soll-Ertrag,
bester Tag, Batterie und Netz. „Drucken / als PDF speichern“ öffnet den Druckdialog des
Browsers; dort wählst du einen Drucker oder „Als PDF speichern“.

Unter [Benachrichtigungen](#benachrichtigungen) schaltest du Monats- und Jahresbericht einzeln
ein: Am ersten Tag jedes Monats kommt ab 8 Uhr eine kurze Zusammenfassung des Vormonats, am
1. Januar die des Vorjahrs.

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
