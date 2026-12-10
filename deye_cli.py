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

VERSION = "0.1.1"  # must match the release tag, CI checks it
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
    "2101006": "bad parameters (time of use needs exactly 6 intervals)",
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
