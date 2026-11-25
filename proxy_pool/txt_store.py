from __future__ import annotations

import ipaddress
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

ENDPOINT_RE = re.compile(
    r"^(?:(?:https?)://)?"
    r"(?P<host>\d{1,3}(?:\.\d{1,3}){3})"
    r":(?P<port>\d{1,5})/?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class TextFileState:
    entries: list[tuple[str, int]]
    invalid_lines: int
    duplicate_lines: int


def parse_endpoint(value: str) -> tuple[str, int]:
    normalized = value.strip()
    match = ENDPOINT_RE.fullmatch(normalized)
    if match is None:
        raise ValueError(f"invalid proxy endpoint: {value!r}")
    host = match.group("host")
    try:
        ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError as exc:
        raise ValueError(f"invalid IPv4 address: {host}") from exc
    port = int(match.group("port"))
    if not 1 <= port <= 65535:
        raise ValueError(f"invalid proxy port: {port}")
    return host, port


class TxtProxyStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def read(self) -> TextFileState:
        if not self.path.exists():
            raise FileNotFoundError(f"proxy file does not exist: {self.path}")
        entries: list[tuple[str, int]] = []
        seen: set[tuple[str, int]] = set()
        invalid_lines = 0
        duplicate_lines = 0
        with self.path.open("r", encoding="utf-8-sig") as handle:
            for raw_line in handle:
                line = raw_line.split("#", 1)[0].strip()
                if not line:
                    continue
                try:
                    endpoint = parse_endpoint(line)
                except ValueError:
                    invalid_lines += 1
                    continue
                if endpoint in seen:
                    duplicate_lines += 1
                    continue
                seen.add(endpoint)
                entries.append(endpoint)
        return TextFileState(entries, invalid_lines, duplicate_lines)

    def write(self, entries: list[tuple[str, int]]) -> None:
        unique: list[tuple[str, int]] = []
        seen: set[tuple[str, int]] = set()
        for host, port in entries:
            normalized = parse_endpoint(f"{host}:{port}")
            if normalized in seen:
                continue
            seen.add(normalized)
            unique.append(normalized)

        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            dir=self.path.parent,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                for host, port in unique:
                    handle.write(f"{host}:{port}\n")
            os.replace(temporary_name, self.path)
        except Exception:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
            raise

    def backup(self) -> Path | None:
        if not self.path.exists():
            return None
        backup_path = self.path.with_suffix(f"{self.path.suffix}.bak")
        shutil.copy2(self.path, backup_path)
        return backup_path
