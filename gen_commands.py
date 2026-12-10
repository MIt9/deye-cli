"""Rebuild commands.json from the vendor's Swagger spec.

    curl -o openapi.json https://eu1-developer.deyecloud.com/v2/api-docs
    python3 gen_commands.py openapi.json
"""
import json
import pathlib
import sys

# Allowlist: anything not listed here is treated as a write and asks for confirmation.
READS = {
    "account-info", "config-battery", "config-system", "config-tou", "device-alertlist",
    "device-history", "device-historyraw", "device-latest", "device-list",
    "device-measurepoints", "order-result", "station-alertlist", "station-authlog-list",
    "station-detail", "station-device", "station-history", "station-history-power",
    "station-latest", "station-list", "station-listwithdevice",
    "strategy-dynamiccontrol-readresult",
}


def name_of(path):
    parts = path.removeprefix("/v1.0/").split("/")
    return "-".join("result" if p.startswith("{") else p.lower() for p in parts)


def main(source):
    text = pathlib.Path(source).read_text(encoding="utf-8")
    text = text.replace("[12583SS]", '["SN"]')  # invalid JSON in the vendor's spec
    spec = json.loads(text, strict=False)
    commands = {}
    for path, methods in spec["paths"].items():
        if path.endswith("/account/token"):
            continue  # used by `login`, not a command
        for method, op in methods.items():
            params = {}
            for p in op.get("parameters", []):
                if p["in"] == "path":
                    params[p["name"]] = {"type": p["type"], "required": True}
                if p["in"] != "body":
                    continue
                model = spec["definitions"][p["schema"]["$ref"].split("/")[-1]]
                for key, prop in model.get("properties", {}).items():
                    info = {"type": prop.get("type", "object")}
                    if key in model.get("required", []):
                        info["required"] = True
                    enum = prop.get("enum") or prop.get("items", {}).get("enum")
                    if enum and key != "deviceType":  # 49 values, only noise in help
                        info["enum"] = enum
                    if prop.get("description"):
                        info["doc"] = " ".join(prop["description"].split())
                    params[key] = info
            name = name_of(path)
            commands[name] = {
                "method": method.upper(),
                "path": path,
                "summary": " ".join(op["summary"].split()),
                "write": name not in READS,
                "params": params,
            }
    missing = READS - set(commands)
    assert not missing, f"reads that vanished from the spec: {missing}"
    out = pathlib.Path(__file__).with_name("commands.json")
    out.write_text(json.dumps(commands, indent=1, sort_keys=True) + "\n")
    print(f"{len(commands)} commands, {len(READS)} reads")


if __name__ == "__main__":
    main(sys.argv[1])
