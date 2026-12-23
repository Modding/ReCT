# ReCT user guide

**English** · [Deutsch](../de/benutzerhandbuch.md) · [Operator guide](operator-guide.md)

ReCT shows the live values and the history of your RCT Power system in the browser and as an
app on your phone. This guide is for people who use a ReCT instance. Setting up a server and
redirecting the inverter are covered in the [operator guide](operator-guide.md).

> ReCT is an independent community open-source project and is not affiliated with
> RCT Power GmbH. Use at your own risk, without any liability or warranty.

All screenshots show a demo system with invented values.

## Contents

1. [Sign in](#sign-in)
2. [Install as an app](#install-as-an-app)
3. [Live view](#live-view)
4. [History](#history)
5. [Details](#details)
6. [Menu](#menu)
7. [Add a system](#add-a-system)
8. [Share a system](#share-a-system)
9. [API keys](#api-keys)
10. [Data export](#data-export)
11. [Notifications](#notifications)
12. [Economics](#economics)
13. [Forecast and expected yield](#forecast-and-expected-yield)
14. [Battery health](#battery-health)
15. [Monitoring](#monitoring)
16. [Reports](#reports)
17. [Questions and problems](#questions-and-problems)

## Sign in

<img src="../images/en/login.png" width="300" alt="Sign-in page">

Sign in with the user name and password you got from the operator of the instance. If the
operator allows it, you can create an account yourself with "Create a new account".

At the bottom of every page:

- **Language:** English or German. Without a choice, ReCT uses the language of your browser.
  The choice is stored in the browser, so set it again on another device.
- **Version:** "ReCT" and a code. It changes with every update and links to the source code.
- **Legal notice and privacy policy**, if the operator has entered them.

## Install as an app

ReCT is a web app: you install it from the browser, without an app store.

- **Android (Chrome):** open ReCT, tap the menu ⋮, then "Install app" or "Add to Home screen".
- **iPhone and iPad (Safari):** open ReCT, tap Share, then "Add to Home Screen".
- **Computer (Chrome or Edge):** click the install icon at the right of the address bar.

After an update the app loads the new version the next time you open it.

## Live view

<img src="../images/en/live.png" width="300" alt="Live view">

The live view updates on its own, about every 20 seconds.

**Energy flow.** Four circles: generation (solar panel), house, grid and battery. The figure
under each circle is the power in kW. Moving dots show where energy flows, e.g. from the solar
panels into the battery. The battery circle also shows the state of charge (SOC) in percent.

**Status rows.** One line each for generation, consumption, grid and battery:

| Row | Badges |
|-----|--------|
| Generation | PRODUCING / NONE |
| Consumption | INDEPENDENT (no grid needed) / PARTLY GRID / FROM GRID |
| Grid | INDEPENDENT (balanced) / IMPORT / EXPORT |
| Battery | CHARGING / DISCHARGING / STANDBY |
| External (S0) | ACTIVE / NONE; only with an external generator on the S0 input |

"Updated … ago" shows the age of the last values.

**Devices.** Only for systems with master and slave inverters: PV power, battery power and
SOC per device. ↑ means the battery is charging, ↓ discharging. ReCT asks each slave for its
PV power through the master. Without that answer, ReCT estimates it as the slave's AC power
minus its battery power, which reads a few percent low.

**Today.** Energy of the current day in kWh: generation, consumption, grid import, grid
export, battery charged and discharged, and self-sufficiency (share of consumption that did
not come from the grid).

**Banners.**

- *Offline:* the inverter has not sent data for more than 10 minutes. Check that it is on
  and has internet access.
- *Faults:* the inverter reports a fault, e.g. "Fault 67: residual current (RCD) > 300 mA".
  The texts come from the community documentation, not from the manufacturer, and can differ
  between firmware versions. If a fault stays, ask an electrician.

On a computer, the same view is wider:

<img src="../images/en/live-desktop.png" width="600" alt="Live view on a computer">

## History

<img src="../images/en/history.png" width="300" alt="History">

**Day.** Choose the day with the arrows or the date field. The chart shows 5-minute means in
kW: generation, consumption, grid and battery; with an external generator also "External".
The dotted line is the SOC with its own scale on the right.

- Grid: above zero import, below zero export.
- Battery: above zero discharging, below zero charging.
- Gaps mean that the system was offline. An admin can fill whole days without any data
  from the inverter's own logs; in master/slave systems such days lack the slaves' PV and
  battery.

**Month.** Bars per day for generation and consumption, below them the totals of the month.
Click a day to open it above.

**Year.** The same per month. A line across the bar shows the generation of the same month one
year before. Click a month to open it.

**All years.** One pair of bars per year with the totals since the first day. Click a year to
open it.

The operator decides how long the 5-minute values are kept (365 days by default). Day totals
are kept without limit.

## Details

<img src="../images/en/details.png" width="300" alt="Details">

All raw values the inverter sends, with unit and age, e.g. battery voltage, temperatures or
the voltage per phase. Type in the filter field to search. This page is meant for
troubleshooting; you do not need it for daily use.

## Menu

<img src="../images/en/menu.png" width="300" alt="Menu">

The menu ☰ at the top right leads to live view, adding and sharing systems, changing your
password, API keys (if available) and the administration (admins only). With more than one
system, switch between them with the name at the top left.

## Add a system

<img src="../images/en/pair.png" width="300" alt="Add a system">

To add your system to your account you need two numbers:

1. the **serial number of the inverter** (on the type plate or in the device information of
   the manufacturer's app; with master and slave: the master),
2. **any battery serial number**: of the battery management (BMS) or of one battery module.

Conditions:

- The system must already send its data to this ReCT server. The operator redirects it; see
  the [operator guide](operator-guide.md#redirect-the-inverter).
- You can only add a system that nobody has added yet. If it belongs to someone already, ask
  that person to share it with you, or ask the admin.
- After five wrong attempts you have to wait 15 minutes.

With the numbers you send a **request**. The admin approves it; then you see the system.
Until then it is listed under "Open requests", where you can also withdraw it. The reason:
anyone who connects to the server as an inverter can claim these serial numbers. If your
account is an admin account, the system is added at once.

## Share a system

<img src="../images/en/share.png" width="300" alt="Share a system">

Everyone who sees a system can give other accounts access, e.g. family members. The other
person needs their own ReCT account. Enter their user name and choose "Share". The list shows
who sees the system already. Only the admin can remove access again.

## API keys

<img src="../images/en/keys.png" width="300" alt="API keys">

With an API key, your own programs read the data of your systems: Home Assistant, Grafana or
a script. Keys can only read; they never change anything. The menu item only appears if the
operator allows API access for your account.

**Create a key:**

1. Enter a name, e.g. "Grafana".
2. Choose "All my systems" (includes systems shared with you later) or single systems.
3. Choose the use: JSON API, Prometheus or both.
4. Choose "Create key" and copy the key at once. It is shown only this one time.

<img src="../images/en/keys-created.png" width="300" alt="New API key">

**Lock or delete.** "Lock" blocks a key until you unlock it. "Delete" removes it for good.
Do one of the two at once if a key got into the wrong hands. The admin can lock and delete
your keys as well.

**Use it.** Send the key in the header `Authorization: Bearer <key>`. Replace
`rect.example.org` with the address of your ReCT instance and `<sn>` with the serial number
of the system.

```sh
curl -H "Authorization: Bearer rect_..." https://rect.example.org/api/v1/inverters
curl -H "Authorization: Bearer rect_..." https://rect.example.org/api/v1/inverters/<sn>/live
```

| Endpoint | Content |
|----------|---------|
| `GET /api/v1/inverters` | systems of the key |
| `GET /api/v1/inverters/<sn>/live` | live values, devices, faults, today's totals |
| `GET /api/v1/inverters/<sn>/day?date=YYYY-MM-DD` | 5-minute means of one day |
| `GET /api/v1/inverters/<sn>/month?month=YYYY-MM` | day totals of one month |
| `GET /api/v1/metrics` | Prometheus text format |

Power values are in W, energy in Wh. Grid: + import, − export. Battery: + discharging,
− charging. At most 60 requests per minute and key; new values arrive about every 20 seconds.

**Home Assistant** (`configuration.yaml`, a key with JSON):

```yaml
rest:
  - resource: https://rect.example.org/api/v1/inverters/<sn>/live
    headers:
      Authorization: !secret rect_api_key   # in secrets.yaml: rect_api_key: "Bearer rect_..."
    scan_interval: 30
    sensor:
      - name: "PV power"
        value_template: "{{ value_json.power.pv }}"
        unit_of_measurement: "W"
        device_class: power
      - name: "Battery SOC"
        value_template: "{{ value_json.power.soc }}"
        unit_of_measurement: "%"
        device_class: battery
      - name: "Grid power"
        value_template: "{{ value_json.power.grid }}"
        unit_of_measurement: "W"
        device_class: power
```

**Prometheus and Grafana** (a key with Prometheus):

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

Metrics: `rect_power_watts{source="pv|pv1|pv2|pv_slave|ext|house|grid|battery"}`,
`rect_battery_soc_percent`, `rect_energy_today_wh{kind=...}`, `rect_online`,
`rect_last_seen_timestamp_seconds`, `rect_device_pv_watts`, `rect_device_battery_watts`,
`rect_device_soc_percent`, `rect_faults_active` and `rect_fault_active{code=...}`. Each has
the label `inverter`. Add the Prometheus server as a data source in Grafana.

## Data export

<img src="../images/en/export.png" width="300" alt="Data export">

Under "Data export" in the menu you download the stored values of your systems, e.g. for
your own analysis in Excel, LibreOffice, Python or InfluxDB. The menu item only appears if
the operator allows the export for your account.

1. **Systems:** "All my systems" or single systems.
2. **Period:** a quick choice (today, this month, this year, everything) or your own dates.
3. **Resolution:**
   - *5 minutes:* mean power per 5 minutes in W, battery charge in percent.
   - *Days* and *months:* energy in Wh.
   - *Everything as ZIP:* all three resolutions plus `info.json` with the systems and units.
4. **Format:**

| Format | For |
|--------|-----|
| CSV | Excel, LibreOffice, Python. "Semicolon, decimal comma" opens directly in German Excel; "Comma, decimal point" suits English Excel and scripts. |
| JSON | Your own programs. |
| Excel (XLSX) | Excel; one sheet per system, real dates and numbers. |
| LibreOffice (ODS) | LibreOffice Calc; one sheet per system. |
| InfluxDB line protocol | `influx write --precision s -b <bucket> -f <file>`; measurement `rect`, tags `inverter` and `resolution`. |

"Download complete export" saves all your systems, the whole period and all resolutions in
one ZIP file, in the format chosen above.

Columns: `pv1_w`, `pv2_w` (PV strings of the master), `pv_slave_w` (PV of the slaves, see Devices), `ext_w` (external
generation), `house_w`, `grid_import_w`, `grid_export_w`, `battery_charge_w`,
`battery_discharge_w`, `soc_percent`; for days and months the same with `_wh`. Times are
local time; in CSV and JSON with the UTC offset, e.g. `2026-12-18T14:05:00+01:00`. A
5-minute row stands for the 5 minutes from that time on.

5-minute values are kept for one year by default, day values for good. Export regularly if
you want to keep the detailed values. At most 10 exports per 10 minutes.

## Notifications

<img src="../images/en/notify.png" width="300" alt="Notifications">

Under "Notifications" in the menu ReCT tells you when something is wrong with your systems.
The menu item only appears if the operator allows notifications for your account. There is
no e-mail; messages arrive as push notifications in the browser or the installed app, and
optionally via [ntfy](https://ntfy.sh).

1. **This device:** "Turn on for this device" asks for permission and registers the browser.
   Do this on every phone or computer that should get messages. On iPhone and iPad this only
   works in the installed app (iOS 16.4 or later), not in Safari itself.
2. **Notify me when …**
   - *the system sends no data for* 15 minutes to 6 hours; one more message when it is back,
   - *the inverter reports a new fault*; one more message when all faults are cleared,
   - *the battery drops below* 5 to 30 %; the next message only after it was 5 % above again,
   - *the insulation resistance is low* and *one PV string delivers clearly less* (see
     [Monitoring](#monitoring)),
   - *monthly report* and *yearly report* (see [Reports](#reports)).

   You switch every notification on and off on its own. Warnings and reports can only be
   switched on if the operator allows monitoring or reports for your account; otherwise the
   switch is greyed out.
3. **ntfy topic (optional):** messages also go to this topic on the ntfy server the operator
   set. Install the ntfy app and subscribe to the same topic. Anyone who knows the topic can
   read along, so it needs at least 16 characters; "Random topic" creates a suitable name.
4. **Test:** sends a test message to all your devices and your ntfy topic.

The rules apply to all systems you see, also shared ones. ReCT checks once a minute.

## Economics

<img src="../images/en/economics.png" width="300" alt="Economics">

Under "Economics" in the menu ReCT turns the energy of the selected system into money. The
menu item only appears if the operator allows it for your account.

**Figures** for a month or a year (buttons "Month" and "Year", arrows to change):

| Figure | Calculation |
|--------|-------------|
| Savings | self-consumed energy (consumption − grid purchase) × purchase price |
| Feed-in revenue | feed-in × feed-in price |
| Total benefit | savings + feed-in revenue |
| Grid costs | grid purchase × purchase price |
| Self-sufficiency | share of consumption not bought from the grid |
| Self-consumption | share of generation used on site (house or battery) |

Below it the same period one year earlier, and a table per day or month (energy in kWh).
ReCT calculates every 5 minutes with the price valid at that moment. Days whose 5-minute
values were already deleted (older than one year by default) use the day totals and the
mean price of the day; they are marked with *.

**Electricity prices** belong to the system: everyone who sees it sees the same prices and can
change them. Add one price for grid purchase and one for feed-in, each valid from a day until
the next price of the same kind. When your tariff changes, add a new price with the new date
instead of changing the old one; past months keep their old price.

| Type | Use |
|------|-----|
| Fixed price | One price in ct/kWh, e.g. 34.90. |
| Time-of-use tariff | Up to three time windows with their own price, e.g. 22:00–06:00 at 27.50; the other price applies outside. Windows may run past midnight. |
| Dynamic tariff, exchange price | Day-ahead price for Germany or Austria from aWATTar, plus your supplier's surcharge and VAT: (price + surcharge) × (1 + VAT). ReCT fetches the prices itself, up to one year back. |
| Dynamic tariff, uploaded CSV | Your own prices per hour or quarter hour, e.g. from your supplier's bill. |

CSV for uploaded prices: one line per interval, time and price in ct/kWh, separated by a
semicolon (decimal comma allowed) or a comma (decimal point). A header line is skipped.

```
time;price
2026-12-01T00:00;31,25
2026-12-01T01:00;29,80
```

Times without an offset are local time. Each price applies until the next line. A new upload
replaces the prices in its time span. Without a price for a moment ReCT shows no amount
rather than a wrong one.

## Forecast and expected yield

<img src="../images/en/forecast.png" width="300" alt="Forecast and expected yield">

Under "Forecast & target" in the menu ReCT shows what the system should generate today and
tomorrow, and what it should generate per month in a typical year. The menu item only appears
if the operator allows it for your account.

Enter the **location and PV arrays** once at the bottom of the page: latitude and longitude
("Use my location" takes the position of the device) and one row per roof side with kWp, tilt
and azimuth (180 = south, 90 = east, 270 = west). System losses: 14 % suits most systems.
Everyone who sees the system sees and changes the same values.

Only the location rounded to about 1 km and the geometry of the arrays go to
[Open-Meteo](https://open-meteo.com) and [PVGIS](https://re.jrc.ec.europa.eu/pvg_tools/), no
data of the system.

- **PV forecast:** expected power per hour for today and tomorrow, with the actual generation
  and your usual consumption of the last two weeks. ReCT fetches the forecast every hour.
- **Good times for large consumers:** hours in which the forecast is at least 1 kW above your
  usual consumption. Run the washing machine, the dishwasher or charge the car then.
- **Accuracy:** how many percent of the forecast the system actually generated over the last
  days. A value far below 100 % for a long time means the array data is wrong or there is
  shade.
- **Expected yield:** expected yield of a typical year per month from PVGIS (European
  Commission), next to the actual yield. Single months vary with the weather; if the system is
  clearly below for many months, check for shade, dirt or module problems.

## Battery health

<img src="../images/en/battery.png" width="300" alt="Battery health">

Under "Battery health" in the menu ReCT shows how the battery at the master is doing, as its
battery management reports it: state of health (SOH), cycles, capacity, temperature, next
calibration and the energy discharged in total. Below are state of health and temperature per
day and the cycles per month. The history starts with the update to this version and fills up
day by day. After two months ReCT estimates by how many percentage points the state of health
falls per year.

## Monitoring

<img src="../images/en/monitoring.png" width="300" alt="Monitoring">

Under "Monitoring" in the menu are the last 90 days:

- **Insulation resistance:** the lowest value per day between the PV modules and earth, with
  the limit at which the inverter shuts down. Low values in the morning after rain are normal.
  A value that falls over weeks points to moisture or a damaged cable, before the inverter
  shuts down.
- **PV strings:** yield of the two inputs of the master per day. Only shown when both inputs
  are in use.
- **Grid voltage and feed-in limit:** highest phase voltage per day, the time at 253 V or more
  and the time at the feed-in limit. In both cases the inverter reduces its power. With the
  forecast ReCT estimates how much energy was lost. This helps when talking to the grid
  operator about voltage that is often too high.

Under [Notifications](#notifications) two warnings can be switched on one by one. ReCT checks
the day before once a day and reports when the insulation resistance falls below half of its
usual value (or below twice the limit), and when a string delivers less than 70 % of its usual
share. ReCT
compares with the 30 days before.

## Reports

<img src="../images/en/report.png" width="300" alt="Report">

Under "Reports" in the menu is a report for a month or a year: generation, consumption, grid
import, feed-in, self-sufficiency, self-consumption, comparison with the year before and the
expected yield, best day, battery and grid. "Print / save as PDF" opens the print dialog of the
browser; choose a printer or "Save as PDF" there.

Under [Notifications](#notifications) you switch on the monthly and the yearly report one by
one: a short summary of the month before arrives on the first day of every month from 8:00, the
one of the year before on 1 January.

## Questions and problems

**The system shows "offline".** The inverter has sent nothing for over 10 minutes. Check
power and internet of the inverter. If it stays offline, tell the operator.

**The values differ from the manufacturer's app.** Small differences are normal: ReCT shows
5-minute means in the history and rounds. In systems with master and slave, ReCT adds up
both devices.

**The app still shows an old version.** Close the app completely and open it again. The
version at the bottom of the page shows what is running.

**I forgot my password.** The admin sets a new one. Change it afterwards under "Change
password".

**I see "Too many failed attempts".** Wait 5 minutes (sign-in) or 15 minutes (adding a system).
