from functools import wraps

from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt

from api import validation as v
from services.errors import RepositoryError, ServiceError
from services.identity import authenticate
from services.runtime import get_service


def endpoint(methods, *, internal=False):
    def decorate(view):
        @csrf_exempt
        @wraps(view)
        async def wrapped(request, **kwargs):
            try:
                if request.method not in methods:
                    raise ServiceError("method_not_allowed", "Method not allowed", 405)
                actor = None if internal else authenticate(request.headers.get("Authorization", ""))
                return await view(request, actor, **kwargs)
            except RepositoryError as exc:
                return JsonResponse({"ok": False, "error": exc.as_dict()}, status=exc.status)
            except RequestDataTooBig:
                return JsonResponse(
                    {"ok": False, "error": {"code": "body_too_large", "message": "Request too large"}},
                    status=413,
                )

        return wrapped

    return decorate


@endpoint({"GET", "POST"})
async def sessions(request, actor):
    service = get_service()
    if request.method == "GET":
        return JsonResponse({"sessions": await service.list_sessions(actor)})
    data = v.body(request, v.SESSION)
    return JsonResponse(await service.create_session(actor, data.get("auto_compaction", True)), status=201)


@endpoint({"GET", "PATCH"})
async def session_detail(request, actor, session_id):
    service = get_service()
    if request.method == "PATCH":
        data = v.body(request, v.CONFIGURE)
        return JsonResponse(await service.configure(actor, session_id, data["auto_compaction"]))
    return JsonResponse(await service.get_session(actor, session_id))


@endpoint({"POST"})
async def messages(request, actor, session_id):
    data = v.body(request, v.MESSAGE)
    return JsonResponse(
        await get_service().submit(actor, session_id, "message", data["message"]),
        status=202,
    )


@endpoint({"POST"})
async def compact(request, actor, session_id):
    data = v.body(request, v.COMPACT)
    return JsonResponse(
        await get_service().submit(actor, session_id, "compact", data.get("instructions", "")), status=202
    )


@endpoint({"POST"})
async def restore(request, actor, session_id):
    v.body(request, v.EMPTY)
    return JsonResponse(await get_service().restore(actor, session_id))


@endpoint({"GET"})
async def run_detail(request, actor, run_id):
    return JsonResponse(await get_service().get_run(actor, run_id))


@endpoint({"GET"})
async def run_content(request, actor, run_id):
    return JsonResponse(await get_service().get_content(actor, run_id))


@endpoint({"POST"})
async def cancel(request, actor, run_id):
    v.body(request, v.EMPTY)
    return JsonResponse(await get_service().cancel(actor, run_id), status=202)


@endpoint({"GET"})
async def events(request, actor, run_id):
    service = get_service()
    await service.get_run(actor, run_id)  # Validate ownership before sending SSE headers.
    after = v.cursor(request)
    response = StreamingHttpResponse(service.stream(actor, run_id, after), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response


@endpoint({"POST"}, internal=True)
async def execute_tool(request, _actor):
    authorization = request.headers.get("Authorization", "")
    token = authorization[7:] if authorization.startswith("Bearer ") else ""
    service = get_service()
    # Authenticate process before parsing any model-controlled arguments.
    if not service.manager.by_token(token):
        raise ServiceError("unauthorized", "Invalid process credential", 401)
    data = v.body(request, v.TOOL)
    result = await service.execute_tool(token, data["name"], data["arguments"], data["call_id"])
    return JsonResponse(result)
