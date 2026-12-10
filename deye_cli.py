"""CLI for Deye solar inverters over the official DeyeCloud OpenAPI.

Every endpoint in commands.json is a command. Reads run freely, writes ask for
confirmation. `login` saves the app keys and a SHA-256 of the account password to
~/.config/deye-cli.json (mode 600), `logout` deletes it.
"""
import argparse
import getpass
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import certifi
import ssl

VERSION = "0.2.0"  # must match the release tag, CI checks it
ROOT = pathlib.Path(__file__).parent
INSTALLER = "https://raw.githubusercontent.com/MIt9/deye-cli/main/install.sh"
CONFIG = pathlib.Path.home() / ".config" / "deye-cli.json"
REGIONS = {
    "eu": "https://eu1-developer.deyecloud.com",
    "us": "https://us1-developer.deyecloud.com",
    "india": "https://india-developer.deyecloud.com",
}
# From the vendor's DeyeCloud skills bundle.
NOTES = {
    "order-sys-tou-update": "Send exactly 6 intervals, time as HH:mm in 5-minute steps. "
                            "`tou` returns time as HHmm: convert before writing it back.",
}
ERROR_HINTS = {
    "2101006": "bad parameters, see deye-cli help <command>",
    "2101019": "wrong credentials, expired token or wrong data center",
    "2101027": "no write permission for this device, ask the station owner",
    "2104004": "the device is still running the previous command, check order-result and retry",
}
SECRET = ("password", "secret", "token")
SHORTCUTS = {
    "status": "station-latest",
    "inverter": "device-latest",
    "stations": "station-listwithdevice",
    "battery": "config-battery",
    "system": "config-system",
    "tou": "config-tou",
}


class ApiError(Exception):
    pass


def load_commands():
    return json.loads((ROOT / "commands.json").read_text())


def post(url, body, token=None, method="POST"):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if method == "GET" else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    context = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(request, timeout=60, context=context) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        raise ApiError(f"HTTP {error.code}: {error.read().decode(errors='replace')[:500]}")
    except json.JSONDecodeError:
        raise ApiError("the server did not answer with JSON")
    if answer.get("success") is False:
        code = str(answer.get("code"))
        hint = f" ({ERROR_HINTS[code]})" if code in ERROR_HINTS else ""
        raise ApiError(f"{code}: {answer.get('msg')}{hint}")
    return answer


def get_token(config):
    body = {"appSecret": config["appSecret"], "password": config["passwordSha256"]}
    login = config["login"]
    body["email" if "@" in login else "username"] = login
    if config.get("companyId"):
        body["companyId"] = config["companyId"]
    url = f"{REGIONS[config['region']]}/v1.0/account/token?appId={config['appId']}"
    answer = post(url, body)
    if not answer.get("accessToken"):
        raise ApiError(f"no token in the answer: {answer.get('msg')}")
    return answer["accessToken"]


class Session:
    def __init__(self, config):
        self.config = config
        self.token = get_token(config)

    def call(self, command, params):
        params = dict(params)
        path = command["path"]
        for key in list(params):
            if "{" + key + "}" in path:
                path = path.replace("{" + key + "}", str(int(params.pop(key))))
        return post(REGIONS[self.config["region"]] + path, params, self.token, command["method"])


def load_config():
    if not CONFIG.exists():
        sys.exit("Not logged in. Run: deye-cli login")
    return json.loads(CONFIG.read_text())


def save_config(path, config):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)  # so the new file always gets mode 600
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(config, file, indent=2)


def find_defaults(answer):
    """First station id and first inverter serial from station-listwithdevice."""
    defaults = {}
    for station in answer.get("stationList") or []:
        defaults.setdefault("stationId", station.get("id"))
        devices = station.get("deviceListItems") or []
        for device in devices:
            if device.get("deviceType") == "INVERTER":
                defaults.setdefault("deviceSn", device.get("deviceSn"))
    return {k: v for k, v in defaults.items() if v}


def with_defaults(command, params, defaults):
    """Fill stationId / deviceSn for reads. Writes must name their target."""
    if command["write"]:
        return params
    params = dict(params)
    wanted = command["params"]
    for key, saved, as_list in (("stationId", "stationId", False), ("deviceSn", "deviceSn", False),
                                ("stationIds", "stationId", True), ("deviceList", "deviceSn", True)):
        if key in wanted and key not in params and saved in defaults:
            params[key] = [defaults[saved]] if as_list else defaults[saved]
    return params


def convert(value, kind):
    if kind == "string":
        return value
    if kind == "array" and not value.startswith("["):
        return value.split(",")
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        sys.exit(f"not a valid {kind}: {value!r}")


def parse_params(command, arguments):
    """Accept key=value pairs or one JSON object."""
    if len(arguments) == 1 and arguments[0].startswith("{"):
        try:
            return json.loads(arguments[0])
        except json.JSONDecodeError as error:
            sys.exit(f"params are not valid JSON: {error}")
    params = {}
    for argument in arguments:
        key, separator, value = argument.partition("=")
        if not separator or key not in command["params"]:
            sys.exit(f"bad parameter {argument!r}. Known: {', '.join(command['params']) or 'none'}")
        params[key] = convert(value, command["params"][key]["type"])
    return params


def redact(value):
    if isinstance(value, dict):
        return {k: "***" if any(s in k.lower() for s in SECRET) else redact(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def show(answer, secrets=False):
    print(json.dumps(answer if secrets else redact(answer), indent=2, ensure_ascii=False))


def format_line(name, command):
    return f"  {'WRITE' if command['write'] else 'read '}  {name:<36} {command['summary']}"


def print_commands(commands, text=""):
    text = text.lower()
    found = {}
    for name, command in sorted(commands.items()):
        if text in f"{name} {command['summary']}".lower():
            found.setdefault(name.split("-")[0], []).append(name)
    titles = {"account": "Account", "config": "Current settings", "device": "Devices",
              "order": "Control the inverter", "station": "Stations", "strategy": "Dynamic control"}
    for group, names in found.items():
        print(f"\n== {titles.get(group, group)} ({len(names)}) ==")
        for name in names:
            print(format_line(name, commands[name]))
    total = sum(map(len, found.values()))
    print(f"\n{total} of {len(commands)} commands" + (f" match {text!r}" if text else ""))


def print_command(name, command):
    print(f"{name}  ({command['method']} {command['path']})")
    print(command["summary"])
    print("WRITE: changes your account or inverter, asks for confirmation."
          if command["write"] else "Reads only.")
    if name in NOTES:
        print(f"Note: {NOTES[name]}")
    for key, info in command["params"].items():
        line = f"  {key:<24} {info['type']}{', required' if info.get('required') else ''}"
        if info.get("enum"):
            line += f": {' | '.join(info['enum'])}"
        print(line)
        if info.get("doc"):
            print(f"      {info['doc']}")


def print_help(commands):
    print("""deye-cli: Deye solar inverters from the terminal (official DeyeCloud API).

START HERE
  deye-cli login              Save your developer app keys and Deye Cloud account
  deye-cli check              Test that the saved login still works
  deye-cli dump               Try the reads, save the answers to ./deye-dump.json
  deye-cli logout             Delete the saved login
  deye-cli update             Install the latest version
  deye-cli version            Show the installed version
  deye-cli outages [days=7]   When the grid was off
  deye-cli loads [days=7] [min=1000]          When something big was on (watts)
  deye-cli watch [every=60] [low=30]          Notify when the grid goes off or comes back

FIND COMMANDS
  deye-cli help               This page with every command
  deye-cli help battery       Search by word
  deye-cli help order-sys-workmode-update     Parameters of one command

RUN
  deye-cli <command> [key=value ...]     or one JSON object: '{"deviceSn": "..."}'
  stationId and deviceSn are filled in for reads; writes need them spelled out.
  Writes ask you to type the command name. --secrets shows tokens in output.

SHORTCUTS""")
    for short, target in SHORTCUTS.items():
        print(f"  deye-cli {short:<18} {commands[target]['summary']}")
    print("\nALL COMMANDS (some need a business account; `dump` shows what yours answers)")
    print_commands(commands)


def login(commands):
    print("Create an app at https://developer.deyecloud.com/app to get AppId and AppSecret.")
    region = input("Data center, eu, us or india [eu]: ").strip().lower() or "eu"
    if region not in REGIONS:
        sys.exit(f"region must be one of: {', '.join(REGIONS)}")
    config = {
        "region": region,
        "appId": input("AppId: ").strip(),
        "appSecret": getpass.getpass("AppSecret (hidden): ").strip(),
        "login": input("Deye Cloud email or username: ").strip(),
        "passwordSha256": hashlib.sha256(getpass.getpass("Deye Cloud password (hidden): ").encode()).hexdigest(),
    }
    company = input("Company id (business accounts only, Enter to skip): ").strip()
    if company:
        config["companyId"] = int(company)
    session = Session(config)  # raises on a bad login, so nothing wrong gets saved
    config["defaults"] = find_defaults(session.call(commands["station-listwithdevice"], {"page": 1, "size": 50}))
    save_config(CONFIG, config)
    print(f"Login OK. Saved to {CONFIG}")
    print(f"Default station / inverter: {config['defaults'] or 'none found on this account'}")


def dump(commands):
    """Try every read we can fill in and save what the API answers."""
    config = load_config()
    session = Session(config)
    now = int(time.time())
    day = time.strftime("%Y-%m-%d")
    sample = {"startTimestamp": now - 86400, "endTimestamp": now, "startAt": day,
              "granularity": 1, "page": 1, "size": 20}
    result, ok = {}, 0
    for name, command in sorted(commands.items()):
        if command["write"]:
            continue
        params = {k: v for k, v in sample.items() if k in command["params"]}
        params = with_defaults(command, params, config.get("defaults", {}))
        missing = [k for k, i in command["params"].items() if i.get("required") and k not in params]
        if missing:
            result[name] = {"__skipped__": f"needs {', '.join(missing)}"}
            print(f"skip {name} (needs {', '.join(missing)})")
            continue
        try:
            result[name] = redact(session.call(command, params))
            ok += 1
            print(f"ok   {name}")
        except (ApiError, OSError) as error:
            result[name] = {"__error__": str(error)}
            print(f"fail {name}: {error}")
    out = pathlib.Path("deye-dump.json").resolve()
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(f"{ok} reads answered, saved {out} (contains serial numbers and location, keep private)")


def find_outages(samples):
    """[(start, end)] where grid voltage is gone, from [(timestamp, volts)]. end is None if still off."""
    found, start = [], None
    for stamp, volts in sorted(samples):
        if volts < 150:
            start = start or stamp
        elif start:
            found.append((start, stamp))
            start = None
    if start:
        found.append((start, None))
    return found


def find_loads(samples, threshold):
    """[(start, end, watts)] where load jumps by threshold or more, from [(timestamp, watts)].

    A load ends when the total falls back below half the threshold above where it started.
    """
    found, previous, base = [], None, None
    for stamp, watts in sorted(samples):
        if base is None:
            if previous is not None and watts - previous >= threshold:
                start, base, peak = stamp, previous, watts
        elif watts >= base + threshold / 2:
            peak = max(peak, watts)
        else:
            found.append((start, stamp, peak - base))
            base = None
        previous = watts
    if base is not None:
        found.append((start, None, peak - base))
    return found


def parse_options(name, arguments, defaults):
    """key=positive-integer options of our own commands."""
    options = dict(defaults)
    for argument in arguments:
        key, _, value = argument.partition("=")
        if key not in options or not value.isdigit() or not int(value):
            usage = " ".join(f"[{k}={v}]" for k, v in defaults.items())
            sys.exit(f"usage: deye-cli {name} {usage}")
        options[key] = int(value)
    return options


def history(commands, days, points):
    """{timestamp: {point: value}} of the saved inverter for the last days."""
    config = load_config()
    command = commands["device-historyraw"]
    params = with_defaults(command, {"measurePoints": points}, config.get("defaults", {}))
    if "deviceSn" not in params:
        sys.exit("no inverter saved, run: deye-cli login")
    session = Session(config)
    now = int(time.time())
    rows = {}
    for start in range(now - days * 86400, now, 86400):  # one day per request
        answer = session.call(command, {**params, "startTimestamp": start,
                                        "endTimestamp": min(start + 86400, now)})
        for row in answer.get("dataList") or []:
            rows[int(row["time"])] = {i["key"]: i["value"] for i in row.get("itemList") or []}
    if not rows:
        sys.exit("no data for this period")
    return rows


def when(stamp):
    return time.strftime("%d.%m %H:%M", time.localtime(stamp))


def duration(seconds):
    return f"{seconds // 3600}h {seconds % 3600 // 60:02}m"


# ponytail: single-phase voltage point only, add the L1/L2/L3 names for three-phase inverters
GRID_VOLTAGE = "gridVoltageL1l2"
LOAD_POWER = "totalConsumptionPower"


def outages(commands, arguments):
    days = parse_options("outages", arguments, {"days": 7})["days"]
    rows = history(commands, days, [GRID_VOLTAGE])
    samples = [(t, float(r[GRID_VOLTAGE])) for t, r in rows.items() if GRID_VOLTAGE in r]
    if not samples:
        sys.exit("no grid voltage data for this period")
    found = find_outages(samples)
    total = 0
    for start, end in found:
        seconds = (end or max(rows)) - start
        total += seconds
        print(f"{when(start)} - {when(end) if end else 'still off':<11}  {duration(seconds)}")
    print(f"\n{len(found)} outages, {duration(total)} without grid. "
          f"Data from {when(min(rows))} to {when(max(rows))}.")


def loads(commands, arguments):
    options = parse_options("loads", arguments, {"days": 7, "min": 1000})
    rows = history(commands, options["days"], [LOAD_POWER, GRID_VOLTAGE])
    samples = [(t, float(r[LOAD_POWER])) for t, r in rows.items() if LOAD_POWER in r]
    if not samples:
        sys.exit("no load data for this period")
    found = find_loads(samples, options["min"])
    for start, end, watts in found:
        off = "  no grid" if float(rows[start].get(GRID_VOLTAGE, 230)) < 150 else ""
        print(f"{when(start)} - {when(end) if end else 'still on':<11}  "
              f"+{watts:>4.0f} W  {duration((end or max(rows)) - start)}{off}")
    print(f"\n{len(found)} loads of {options['min']} W or more. 5-minute samples: shorter ones can be "
          f"missed, appliances running together count as one.")


RESERVE = 20  # % of battery the forecast leaves untouched


def forecast(values):
    """How long the battery lasts at the current draw."""
    soc = float(values["soc"])
    # ponytail: nominal 51.2 V lithium pack, make it a setting for other battery voltages
    capacity = float(values["batteryRatedCapacity"]) * 51.2
    watts = float(values.get("batteryPower") or 0)
    if watts <= 0:  # not discharging yet: house load plus the inverter's own ~90 W
        watts = float(values[LOAD_POWER]) + 90
    left = max(soc - RESERVE, 0) / 100 * capacity / watts
    return f"Battery {soc:.0f}%, at {watts:.0f} W about {duration(int(left * 3600))} until {RESERVE}%."


def check_power(state, values, low):
    """(new state, messages to send) for one reading of the inverter."""
    off = float(values[GRID_VOLTAGE]) < 150
    is_low = off and float(values["soc"]) <= low
    messages = []
    if off != state.get("off", False):
        messages.append(f"Grid is off. {forecast(values)}" if off else
                        f"Grid is back. Battery {float(values['soc']):.0f}%.")
    if is_low and not state.get("low"):
        messages.append(f"Battery low. {forecast(values)}")
    return {"off": off, "low": is_low}, messages


def notify(message):
    """Desktop notification where there is one; the message is printed anyway."""
    if sys.platform == "darwin":
        command = ["osascript", "-e", "on run argv", "-e",
                   'display notification (item 1 of argv) with title "Deye" sound name "Glass"',
                   "-e", "end run", message]
    else:
        command = ["notify-send", "Deye", message]
    env = dict(os.environ)
    env.pop("LD_LIBRARY_PATH", None)  # same PyInstaller problem as in update()
    try:
        subprocess.run(command, env=env, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def watch(commands, arguments):
    options = parse_options("watch", arguments, {"every": 60, "low": 30})
    config = load_config()
    command = commands["device-latest"]
    params = with_defaults(command, {}, config.get("defaults", {}))
    if "deviceList" not in params:
        sys.exit("no inverter saved, run: deye-cli login")
    every = max(options["every"], 60)  # the data does not change faster
    print(f"Checking every {every} s, battery warning at {options['low']}%. Ctrl+C to stop.", flush=True)
    session, state, first = None, {}, True
    while True:
        try:
            session = session or Session(config)
            device = session.call(command, params)["deviceDataList"][0]
            values = {i["key"]: i["value"] for i in device["dataList"]}
            state, messages = check_power(state, values, options["low"])
            if first:
                print(f"{when(time.time())}  Grid {'off' if state['off'] else 'on'}. {forecast(values)}", flush=True)
                first = False
            for message in messages:
                print(f"{when(time.time())}  {message}", flush=True)
                notify(message)
        except (ApiError, OSError, LookupError, ValueError) as error:
            session = None  # log in again next time, the token may have expired
            print(f"{when(time.time())}  no data: {error!r}", file=sys.stderr, flush=True)
        time.sleep(every)


def run(name, command, arguments, secrets):
    config = load_config()
    params = with_defaults(command, parse_params(command, arguments), config.get("defaults", {}))
    missing = [k for k, i in command["params"].items() if i.get("required") and k not in params]
    if missing:
        sys.exit(f"missing {', '.join(missing)}. See: deye-cli help {name}")
    if command["write"]:
        print(f"WRITE: {name}: {command['summary']}")
        print("params:", json.dumps(params, ensure_ascii=False))
        if input(f"Type '{name}' to send: ").strip() != name:
            sys.exit("cancelled")
    answer = Session(config).call(command, params)
    show(answer, secrets)
    if command["write"] and answer.get("orderId"):
        print(f"Check the result: deye-cli order-result orderId={answer['orderId']}", file=sys.stderr)


def selftest(commands):
    assert len(commands) >= 38
    assert not commands["station-latest"]["write"]
    assert commands["order-sys-workmode-update"]["write"]
    assert all(c["write"] for n, c in commands.items() if n.startswith("order-") and n != "order-result")
    assert all(target in commands for target in SHORTCUTS.values())
    assert all(target in commands for target in NOTES)
    defaults = find_defaults({"stationList": [{"id": 7, "deviceListItems": [
        {"deviceType": "COLLECTOR", "deviceSn": "L"}, {"deviceType": "INVERTER", "deviceSn": "I"}]}]})
    assert defaults == {"stationId": 7, "deviceSn": "I"}
    assert with_defaults(commands["device-latest"], {}, defaults) == {"deviceList": ["I"]}
    assert with_defaults(commands["order-sys-workmode-update"], {}, defaults) == {}
    assert parse_params(commands["station-latest"], ["stationId=5"]) == {"stationId": 5}
    assert parse_params(commands["station-device"], ["stationIds=[1,2]"]) == {"stationIds": [1, 2]}
    assert parse_params(commands["config-tou"], ["deviceSn=0012"]) == {"deviceSn": "0012"}
    assert redact({"a": [{"accessToken": "x", "sn": "y"}]}) == {"a": [{"accessToken": "***", "sn": "y"}]}
    assert find_outages([(4, 0), (1, 230), (2, 0), (3, 0)]) == [(2, None)]
    assert find_outages([(1, 0), (2, 230), (3, 20), (4, 225)]) == [(1, 2), (3, 4)]
    assert find_loads([(1, 100), (2, 2100), (3, 1900), (4, 150)], 1000) == [(2, 4, 2000)]
    assert find_loads([(1, 100), (2, 900), (3, 100), (4, 1500)], 1000) == [(4, None, 1400)]
    reading = {GRID_VOLTAGE: "0", "soc": "70", "batteryRatedCapacity": "100", "batteryPower": "512"}
    state, messages = check_power({}, reading, 30)
    assert messages == ["Grid is off. Battery 70%, at 512 W about 5h 00m until 20%."]
    assert check_power(state, reading, 30)[1] == []  # says it once
    state, messages = check_power(state, {**reading, "soc": "30"}, 30)
    assert len(messages) == 1 and messages[0].startswith("Battery low.")
    assert check_power(state, {**reading, GRID_VOLTAGE: "230"}, 30)[1] == ["Grid is back. Battery 70%."]
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "c.json"
        save_config(path, {"a": 1})
        save_config(path, {"a": 2})
        assert path.stat().st_mode & 0o777 == 0o600
    assert ssl.create_default_context(cafile=certifi.where())
    print(f"ok, {len(commands)} commands")


def update():
    """Re-run the installer, replacing this install with the latest release."""
    if not getattr(sys, "frozen", False):
        sys.exit("Running from source: update with `git pull`.")
    env = dict(os.environ)
    env.pop("LD_LIBRARY_PATH", None)  # PyInstaller's bundled libs break system curl
    script = subprocess.run(["curl", "-fsSL", INSTALLER], env=env, capture_output=True)
    if script.returncode or subprocess.run(["sh"], input=script.stdout, env=env).returncode:
        sys.exit("Update failed.")


def dispatch(args, commands):
    if args.version or args.command == "version":
        return print(f"deye-cli {VERSION}")
    if args.help or args.command in (None, "help", "list"):
        word = args.arguments[0] if args.arguments else (args.command if args.help else "") or ""
        word = SHORTCUTS.get(word, word)
        if word in commands:
            return print_command(word, commands[word])
        return print_commands(commands, word) if word not in ("", "help", "list") else print_help(commands)
    if args.command == "login":
        return login(commands)
    if args.command == "check":
        Session(load_config())
        return print("Login OK")
    if args.command == "logout":
        CONFIG.unlink(missing_ok=True)
        return print(f"deleted {CONFIG}")
    if args.command == "update":
        return update()
    if args.command == "selftest":
        return selftest(commands)
    if args.command == "dump":
        return dump(commands)
    if args.command == "outages":
        return outages(commands, args.arguments)
    if args.command == "loads":
        return loads(commands, args.arguments)
    if args.command == "watch":
        return watch(commands, args.arguments)
    name = SHORTCUTS.get(args.command, args.command)
    if name not in commands:
        sys.exit(f"unknown command {name!r}, try: deye-cli help {name.split('-')[0]}")
    run(name, commands[name], args.arguments, args.secrets)


def main():
    parser = argparse.ArgumentParser(prog="deye-cli", add_help=False)
    parser.add_argument("command", nargs="?")
    parser.add_argument("arguments", nargs="*")
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--secrets", action="store_true")
    parser.add_argument("-v", "--version", action="store_true")
    args = parser.parse_intermixed_args()
    try:
        dispatch(args, load_commands())
    except ApiError as error:
        sys.exit(f"DeyeCloud error: {error}")
    except OSError as error:
        sys.exit(f"Network error: {error}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\ncancelled")


if __name__ == "__main__":
    main()
