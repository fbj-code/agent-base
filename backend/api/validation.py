import json

from jsonschema import Draft7Validator

from services.errors import ServiceError


def object_schema(properties=None, required=()):
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }


EMPTY = object_schema()
SESSION = object_schema({"auto_compaction": {"type": "boolean"}})
MESSAGE = object_schema({"message": {"type": "string", "minLength": 1, "maxLength": 32768}}, ["message"])
COMPACT = object_schema({"instructions": {"type": "string", "maxLength": 4096}})
CONFIGURE = object_schema({"auto_compaction": {"type": "boolean"}}, ["auto_compaction"])
TOOL = object_schema(
    {
        "name": {"type": "string", "maxLength": 64},
        "arguments": {"type": "object"},
        "call_id": {"type": "string", "minLength": 1, "maxLength": 256},
    },
    ["name", "arguments", "call_id"],
)


def body(request, schema):
    if request.content_type != "application/json":
        raise ServiceError("unsupported_media_type", "Use Content-Type: application/json", 415)
    if len(request.body) > 64 * 1024:
        raise ServiceError("body_too_large", "Request body exceeds 64 KiB", 413)
    try:
        result = json.loads(request.body or b"{}", parse_constant=_invalid_constant)
    except (ValueError, UnicodeError):
        raise ServiceError("invalid_json", "Invalid JSON request body", 400) from None
    errors = list(Draft7Validator(schema).iter_errors(result))
    if errors:
        raise ServiceError("invalid_request", errors[0].message[:1000], 422)
    return result


def cursor(request):
    value = request.headers.get("Last-Event-ID", request.GET.get("after", "0"))
    try:
        result = int(value)
        if result < 0:
            raise ValueError
        return result
    except ValueError:
        raise ServiceError("invalid_cursor", "Event cursor must be a nonnegative integer", 422) from None


def _invalid_constant(_value):
    raise ValueError("Non-finite JSON number")
