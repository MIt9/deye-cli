---
name: deye-cli-usage
description: How to use the `deye-cli` command to read a Deye solar inverter and station through DeyeCloud - current power, battery SOC, generation history, alerts, diagnostics - and how to change inverter settings safely. Use when asked about the user's solar station, inverter or home battery, how much was generated or bought from the grid, why the station is not generating, or why deye-cli returns an error.
---

# deye-cli usage

`deye-cli help` lists every command, `deye-cli help <command>` shows its parameters. Parameters go as `key=value`; arrays as `a,b`. `stationId` and `deviceSn` are filled in for reads. Not logged in: ask the user to run `deye-cli login` themselves.

## Writes

`order-*` (except `order-result`), `strategy-dynamiccontrol`, `station-create`, `device-register`, `device-addlogger`, `device-deletelogger` change the inverter or account. Run one only when the user asked for that exact change. Show the command and parameters first; the confirmation prompt is theirs to answer.

- `strategy-dynamiccontrol-read` sends a command to the device, so it counts as a write.
- A device runs one command at a time (`2104004`). Check `order-result orderId=...` before the next.
- `order-sys-tou-update`: exactly 6 intervals, time `HH:mm` in 5-minute steps. `tou` returns `HHmm`, so convert.

## Reads

| Question | Command |
|---|---|
| What is happening now | `status` (power, battery SOC), `inverter` (all measurements) |
| When was the grid off | `outages days=7` (5-minute samples, single-phase inverters) |
| What draws a lot of power | `loads days=7 min=1000` (jumps in total load; it cannot name the appliance) |
| Tell me when the grid goes off | `watch` (runs until stopped, so start it in the background) |
| Is something broken | `stations` (online state), `device-alertlist startTimestamp=... endTimestamp=...`, `station-alertlist` (same parameters) |
| Daily energy in kWh | `device-history granularity=2 startAt=YYYY-MM-DD endAt=YYYY-MM-DD` |
| Station totals | `station-history granularity=2 startAt=... endAt=...` |
| Power curve | `station-history-power startTimestamp=... endTimestamp=...` |
| Curve of one measurement | `device-measurepoints` for names, then `device-historyraw measurePoints=A,B startTimestamp=... endTimestamp=...` |
| Battery settings | `battery`, `system`, `tou` (not supported by every model) |

## Parameter limits

From the vendor's DeyeCloud skills bundle (v261118d), mostly not re-checked here.

- Timestamps are Unix seconds. Alert windows: 180 days at most.
- `station-history granularity`: 1 = 5-minute power, one day only; 2 = days, 31 at most; 3 = months `YYYY-MM`, 12 at most; 4 = years `YYYY`.
- `device-history`: `measurePoints` is required with `granularity=1` and rejected with `granularity=2`.
- `device-latest`: 10 devices per call at most.
- About 60 requests a minute and 100,000 a month. Data refreshes every 1-5 minutes; do not poll faster than once a minute.

## Reading the data

- `null` or an empty list means no data, not zero. Check `lastUpdateTime` / `collectionTime`; if over an hour old, say the device may be offline.
- `ElectricityPurchasing` leaves out grid energy that went into the battery.
- `ChargingCapacity` includes charging from both solar and grid.
- Station alerts can be empty while device alerts are not: check both.
- A resolved alert is history, not a current fault.
- Do not estimate money: the CLI returns no tariffs.

## Errors

| Code | Meaning |
|---|---|
| `2101006` | bad parameters; the message says which |
| `2101012` | date range too long |
| `2101019` | bad or expired token, wrong data center, or (`device-list`) needs a business account |
| `2101027` | no write permission for this device |
| `2101048` | business accounts only |
| `2104004` | previous command still running |
| `2104005` | device type does not support this call |
| `2104006` | device offline |
| `2106001` | this model does not support the setting |

`deye-cli dump` saves serial numbers and the station's location to `deye-dump.json`: never publish it.
