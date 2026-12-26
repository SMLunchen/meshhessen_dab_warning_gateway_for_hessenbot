"""Loading and applying the shared JSON Schemas (contracts/schema)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

SCHEMA_VERSION = "1.0"
# The processor interface has its own version: 1.1 added results of several radio messages
# (constraints.max_parts / target_parts, response.parts / parts_needed). The envelope did not change.
PROCESSOR_SCHEMA_VERSION = "1.1"

ENVELOPE = "urn:meshhessen:dab-warning:v1:warning-envelope"
RECEIVER_STATUS = "urn:meshhessen:dab-warning:v1:receiver-status"
INGEST_ACK = "urn:meshhessen:dab-warning:v1:ingest-ack"
PROCESSOR_REQUEST = "urn:meshhessen:dab-warning:v1:processor-request"
PROCESSOR_RESPONSE = "urn:meshhessen:dab-warning:v1:processor-response"


class ContractError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors[:5]))
        self.errors = errors


class Contracts:
    def __init__(self, contracts_dir: str | Path) -> None:
        self.dir = Path(contracts_dir)
        schema_dir = self.dir / "schema"
        resources = []
        self._schemas: dict[str, dict] = {}
        for path in sorted(schema_dir.glob("*.schema.json")):
            schema = json.loads(path.read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)
            self._schemas[schema["$id"]] = schema
            resources.append((schema["$id"], Resource.from_contents(schema)))
        if ENVELOPE not in self._schemas:
            raise FileNotFoundError(f"no contract schemas found in {schema_dir}")
        self._registry = Registry().with_resources(resources)
        self._validators = {
            schema_id: Draft202012Validator(schema, registry=self._registry)
            for schema_id, schema in self._schemas.items()
        }

    def errors(self, schema_id: str, instance: object) -> list[str]:
        validator = self._validators[schema_id]
        out = []
        for error in sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path)):
            where = "/".join(str(p) for p in error.absolute_path) or "(root)"
            out.append(f"{where}: {error.message[:300]}")
        return out

    def validate(self, schema_id: str, instance: object) -> None:
        errors = self.errors(schema_id, instance)
        if errors:
            raise ContractError(errors)

    def schema(self, schema_id: str) -> dict:
        return self._schemas[schema_id]


@lru_cache(maxsize=4)
def load_contracts(contracts_dir: str) -> Contracts:
    return Contracts(contracts_dir)
