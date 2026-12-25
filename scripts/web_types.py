"""Write the panel's TypeScript types from the API's own schema.

    PYTHONPATH=src python scripts/web_types.py

The panel never declares by hand what the API sends, and a test fails when this file is stale.
"""

from pathlib import Path
from typing import Any

from counterclerk.api import Settings, create_app
from counterclerk.model import Claude

TARGET = Path(__file__).parents[1] / "web" / "src" / "types.ts"
PLAIN = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean"}


def spell(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in schema:
        return " | ".join(spell(s) for s in schema["anyOf"])
    if "enum" in schema:
        return " | ".join(f'"{value}"' for value in schema["enum"])
    match schema.get("type"):
        case "null":
            return "null"
        case "array":
            return f"{spell(schema['items'])}[]"
        case "object" if "properties" not in schema:
            return "Record<string, unknown>"
        case str(kind) if kind in PLAIN:
            return PLAIN[kind]
    raise ValueError(f"no spelling for {schema}")


def types(openapi: dict[str, Any]) -> str:
    """Every model a route answers with, and whatever those are made of."""
    schemas: dict[str, dict[str, Any]] = openapi["components"]["schemas"]
    wanted: list[str] = []

    def want(schema: Any) -> None:
        if isinstance(schema, dict):
            name = str(schema.get("$ref", "")).rsplit("/", 1)[-1]
            if name and name not in wanted:
                wanted.append(name)
                want(schemas[name])
            schema = list(schema.values())
        if isinstance(schema, list):
            for part in schema:
                want(part)

    for path in openapi["paths"].values():
        for route in path.values():
            want([answer for code, answer in route["responses"].items() if code.startswith("2")])
    parts = ["// Written by scripts/web_types.py from the API's schema. Do not edit.\n"]
    for name in sorted(wanted):
        schema = schemas[name]
        if "properties" not in schema:
            parts.append(f"export type {name} = {spell(schema)};\n")
            continue
        # A model that is sent always has every field, whether or not it may be left out.
        fields = "".join(f"  {k}: {spell(v)};\n" for k, v in schema["properties"].items())
        parts.append(f"export interface {name} {{\n{fields}}}\n")
    return "\n".join(parts)


def from_the_api() -> str:
    """Building the app opens no connection, so none of these has to be real."""
    settings = Settings(
        database_url="postgresql://nowhere",
        session_secret="x" * 32,
        tools_url="http://nowhere",
        tools_secret="x" * 32,
        model_id="claude-haiku-5-5",
        day_usd=0,
        month_usd=0,
    )
    return types(create_app(settings, model=Claude("unused")).openapi())


if __name__ == "__main__":
    TARGET.write_text(from_the_api())
    print(f"wrote {TARGET}")
