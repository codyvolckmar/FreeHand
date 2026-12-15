"""Explicit local memory operations and compatibility with a loopback companion."""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

PROTOCOL = "neural-commits-bridge/v1"
MAX_INPUT = 64 * 1024
MAX_RESPONSE = 1024 * 1024
FIELDS = ("value", "status")
SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", re.ASCII)


class MemoryError(Exception):
    """A safe error to display without credentials or response bodies."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def connection(path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise MemoryError("Companion connection file is too large.")
        config = json.loads(raw)
        if config["protocol"] != PROTOCOL:
            raise MemoryError("Unsupported companion protocol.")
        addr = urlsplit(config["url"])
        if (addr.scheme != "http" or addr.hostname not in ("127.0.0.1", "::1")
                or not 1 <= (addr.port or 0) <= 65535 or addr.username is not None
                or addr.password is not None or addr.path not in ("", "/") or addr.query or addr.fragment):
            raise MemoryError("The companion must use a loopback HTTP address with an explicit port.")
        token = config["token"]
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24,256}", token):
            raise MemoryError("Invalid companion connection credential.")
        return urlunsplit(("http", addr.netloc, "", "", "")), token
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise MemoryError("Companion connection file is missing or invalid. See freehand memory --help.") from error


def call(config_path, endpoint, payload=None):
    origin, token = connection(config_path)
    request = Request(origin + endpoint, data=None if payload is None else json.dumps(payload).encode("utf-8"),
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                               "Accept": "application/json"})
    # Reuse neither proxy settings nor redirects with a local bearer credential.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=100) as response:
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise MemoryError("The companion response is too large.")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise MemoryError("The companion returned an unexpected response.")
        return result
    except HTTPError as error:
        raise MemoryError(f"The companion rejected the request (HTTP {error.code}).") from error
    except (URLError, OSError, ValueError) as error:
        raise MemoryError("The local companion is unavailable or returned invalid JSON.") from error


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--connection", type=Path, default=os.environ.get("FREEHAND_MEMORY_CONNECTION"),
                        help="use an existing loopback companion connection")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="check the local memory adapter and its model binding")
    init = commands.add_parser("init", help="bind built-in memory to an installed local Ollama model")
    init.add_argument("--model", help="defaults to the current local model")
    read = commands.add_parser("read", help="read a published claim by its exact scope ID")
    read.add_argument("scope", help="explicit scope ID")
    read.add_argument("--field", action="append", choices=FIELDS,
                      help="value or status (repeat to select both; default is both)")
    propose = commands.add_parser("propose", help="stage claim JSON for independent local approval")
    propose.add_argument("file", help="JSON file or - for stdin")
    parser.set_defaults(func=run)


def proposal(path):
    if path == "-":
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    else:
        with Path(path).expanduser().open("rb") as stream:
            raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise MemoryError("The proposal is too large.")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise MemoryError("The proposal must be a JSON object.")
    return payload


def read_request(scope, fields):
    if not SCOPE.fullmatch(scope):
        raise MemoryError("An exact scope ID is required.")
    if not fields or set(fields) - set(FIELDS) or len(set(fields)) != len(fields):
        raise MemoryError("Select value and/or status once each.")
    return {"scope": scope, "fields": fields}


def check_read(result, scope, fields):
    answer = result.get("result")
    if (result.get("scope") != scope or not isinstance(answer, dict)
            or set(answer) != set(fields) or not all(isinstance(value, str) for value in answer.values())):
        raise MemoryError("The memory response did not match the selected scope and fields.")
    return result


def run(args: argparse.Namespace) -> int:
    if args.connection is None:
        from freehand.memory_native import access
    else:
        def access(endpoint, payload=None):
            return call(args.connection, endpoint, payload)

    try:
        if args.command == "status":
            result = access("/health")
            if result.get("protocol") != PROTOCOL:
                raise MemoryError("The local service returned a different protocol.")
        elif args.command == "init":
            if args.connection is not None:
                raise MemoryError("Use the companion's init command with a separate connection.")
            result = access("/init", {"model": args.model})
        elif args.command == "read":
            fields = args.field or list(FIELDS)
            result = check_read(access("/v1/claims/read", read_request(args.scope, fields)), args.scope, fields)
        else:
            result = access("/v1/claims/propose", proposal(args.file))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except MemoryError as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError):
        print("Could not read the proposal file as JSON.", file=sys.stderr)
    return 1


def terminal(command, config):
    from freehand.memory_native import access

    try:
        action, *parts = shlex.split(command) or ["status"]
        if action in ("init", "status") and not parts:
            return access("/init" if action == "init" else "/health", config=config)
        if action == "read" and parts:
            scope, *fields = parts
            fields = fields or list(FIELDS)
            result = access("/v1/claims/read", read_request(scope, fields), config=config)
            return check_read(result, scope, fields)
        if action == "propose" and len(parts) == 1 and parts[0] != "-":
            return access("/v1/claims/propose", proposal(parts[0]), config=config)
        if action == "approve" and len(parts) == 2:
            return access("/approve", dict(candidate=parts[0], receipt=parts[1]), config=config)
        if action == "rollback" and len(parts) == 3:
            return access("/rollback", dict(scope=parts[0], target=parts[1], epoch=int(parts[2])), config=config)
    except (ValueError, OSError) as error:
        raise MemoryError("Could not read the operation arguments or file.") from error
    raise MemoryError("Use /memory status, init, read SCOPE [value status], propose FILE, approve ID RECEIPT, "
                      "or rollback SCOPE ID EPOCH.")
