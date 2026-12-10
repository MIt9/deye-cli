# deye-cli

Deye solar inverters from the terminal, over the official [DeyeCloud OpenAPI](https://developer.deyecloud.com). All 40 API operations: station and battery data, history, alerts, work mode, time of use, charge and sell limits.

Unofficial project, not affiliated with Deye.

**Status:** reads verified on a personal account with a single-phase hybrid inverter (EU data center): station and device data, history and alerts work. On that inverter `battery`, `system` and `tou` answer `2106001: config point not supported`; `device-list` and `station-authlog-list` are for business accounts. No write has been tried.

## Install

macOS and Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/MIt9/deye-cli/main/install.sh | sh
```

## Set up

1. Your inverter is already in the Deye Cloud app.
2. Sign in at <https://developer.deyecloud.com/app>, create an application, copy **AppId** and **AppSecret**.
3. `deye-cli login`

The login is saved to `~/.config/deye-cli.json` (mode 600): AppSecret and a SHA-256 of your password, not encrypted. That hash is enough to log in, so treat the file as a password. `deye-cli logout` deletes it.

## Use

```sh
deye-cli status        # station now: generation, consumption, battery
deye-cli inverter      # all inverter measurements
deye-cli battery       # battery settings
deye-cli system        # work mode settings
deye-cli tou           # time of use schedule
deye-cli stations      # stations and their devices
deye-cli outages days=7   # when the grid was off
deye-cli loads min=1000   # when something drawing 1 kW or more was on
deye-cli watch            # notify when the grid goes off or comes back, and on low battery

deye-cli help                                # every command
deye-cli help battery                        # search
deye-cli help order-sys-workmode-update      # parameters of one command

deye-cli station-history granularity=2 startAt=2026-12-01 endAt=2026-12-10
deye-cli order-sys-workmode-update deviceSn=YOUR_SN workMode=ZERO_EXPORT_TO_CT
```

Reads fill in your station id and inverter serial. Writes need them spelled out and ask you to type the command name before anything is sent. A write returns an `orderId`; check it with `deye-cli order-result orderId=...`.

**Writes change how your inverter charges, discharges and exports to the grid.** `order-customcontrol` sends raw Modbus. Use them only if you know what the setting does.

Data centers: `eu` (Europe, Africa, Asia-Pacific), `us` (Americas), `india`. The API allows about 60 requests a minute, and data refreshes every 1-5 minutes, so poll no faster than once a minute. A device runs one command at a time.

`deye-cli dump` tries the reads and saves the answers to `deye-dump.json`. It contains serial numbers and your station's location, so do not publish it.

## From source

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python deye_cli.py selftest
```

`gen_commands.py` rebuilds `commands.json` from the vendor's Swagger spec.
