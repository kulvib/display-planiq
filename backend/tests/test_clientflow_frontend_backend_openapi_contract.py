from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from service1.main import app


REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "frontend" / "tests" / "contracts" / "clientflowFrontendBackendContract.json"


def _contract() -> dict[str, Any]:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def _resolve_ref(openapi: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if not ref:
        return schema
    prefix = "#/components/schemas/"
    assert ref.startswith(prefix), f"Unsupported OpenAPI ref: {ref}"
    name = ref[len(prefix):]
    return openapi["components"]["schemas"][name]


def _schema_property_names(openapi: dict[str, Any], schema: dict[str, Any] | None) -> set[str]:
    if not schema:
        return set()
    schema = _resolve_ref(openapi, schema)
    names = set((schema.get("properties") or {}).keys())
    for key in ("allOf", "anyOf", "oneOf"):
        for child in schema.get(key) or []:
            names.update(_schema_property_names(openapi, child))
    return names


def _response_item_schema(openapi: dict[str, Any], schema: dict[str, Any] | None) -> dict[str, Any] | None:
    if not schema:
        return None
    schema = _resolve_ref(openapi, schema)
    if schema.get("type") == "array":
        return schema.get("items")
    for key in ("anyOf", "oneOf"):
        for child in schema.get(key) or []:
            resolved = _resolve_ref(openapi, child)
            if resolved.get("type") == "array":
                return resolved.get("items")
    return None


def _json_schema(content: dict[str, Any] | None) -> dict[str, Any] | None:
    if not content:
        return None
    media = content.get("application/json")
    if not isinstance(media, dict):
        return None
    schema = media.get("schema")
    return schema if isinstance(schema, dict) else None


def test_frontend_clientflow_contract_matches_actual_fastapi_routes_and_schemas():
    """Cross-check the reviewed frontend contract against FastAPI's actual app schema.

    This intentionally uses ``app.openapi()`` rather than reading router source text.
    Frontend execution of the same contract is covered in the Node/Vite test that
    consumes the same JSON contract file.
    """

    contract = _contract()
    assert contract["schema_version"] == 1
    openapi = app.openapi()
    paths = openapi["paths"]

    for operation in contract["operations"]:
        path = operation["path"]
        method = operation["method"].lower()
        assert path in paths, f"Frontend operation {operation['name']} has no backend route {path}"
        assert method in paths[path], f"Frontend operation {operation['name']} expects {method.upper()} {path}"
        backend_operation = paths[path][method]

        request_properties = set(operation.get("request_properties") or [])
        if request_properties:
            request_schema = _json_schema((backend_operation.get("requestBody") or {}).get("content"))
            actual = _schema_property_names(openapi, request_schema)
            assert request_properties <= actual, (
                f"{operation['name']} request drift: frontend requires {sorted(request_properties)}, "
                f"backend schema exposes {sorted(actual)}"
            )

        success_status = str(operation["success_status"])
        responses = backend_operation.get("responses") or {}
        assert success_status in responses, (
            f"{operation['name']} expects success HTTP {success_status}, backend declares {sorted(responses)}"
        )
        response_schema = _json_schema((responses[success_status] or {}).get("content"))

        response_properties = set(operation.get("response_properties") or [])
        if response_properties:
            actual = _schema_property_names(openapi, response_schema)
            assert response_properties <= actual, (
                f"{operation['name']} response drift: frontend requires {sorted(response_properties)}, "
                f"backend schema exposes {sorted(actual)}"
            )

        response_item_properties = set(operation.get("response_item_properties") or [])
        if response_item_properties:
            item_schema = _response_item_schema(openapi, response_schema)
            actual = _schema_property_names(openapi, item_schema)
            assert response_item_properties <= actual, (
                f"{operation['name']} list-item drift: frontend requires {sorted(response_item_properties)}, "
                f"backend schema exposes {sorted(actual)}"
            )



def _live_http_operations(routes, prefix=""):
    """Inspect both eager routes and FastAPI's lazy included-router wrappers."""
    for route in routes:
        path = getattr(route, "path", None)
        if path is not None:
            for method in getattr(route, "methods", ()) or ():
                yield method, prefix + path
            continue
        original = getattr(route, "original_router", None)
        context = getattr(route, "include_context", None)
        if original is not None:
            assert context is not None, "Included router has no prefix context"
            yield from _live_http_operations(original.routes, prefix + context.prefix)


def test_running_app_exposes_only_managed_release_administration():
    paths = app.openapi()["paths"]
    live = set(_live_http_operations(app.routes))
    documented = {(method.upper(), path) for path, operations in paths.items()
                  for method in operations if method in {"get", "post", "put", "patch", "delete", "head", "options", "trace"}}
    admin = "/api/clientflow/release-administration"
    standard = "/api/clientflow/standard-deployments"
    assert {(method, path) for method, path in live if path == admin or path.startswith(admin + "/")} == {
        ("GET", admin),
        ("GET", admin + "/live-browser-checkpoint/{client_id}"),
        ("GET", admin + "/live-browser-order-receipts/{client_id}"),
        ("POST", admin + "/live-browser-receipt/{client_id}"),
        ("GET", admin + "/rotation-inventory"),
        ("POST", admin + "/rotation-inventory"),
        ("GET", admin + "/rotation-inventory/{survey_id}"),
        ("GET", admin + "/retention/clients/{client_id}"),
        ("GET", admin + "/rollback/batches/{request_id}"),
        ("POST", admin + "/rollback/batches"),
        ("POST", admin + "/rollback/approval-batches"),
        ("GET", admin + "/rollback/approval-batches/{request_id}"),
        ("GET", admin + "/rollback/clients/{client_id}/preview"),
        ("POST", admin + "/rollback/clients/{client_id}/inventory"),
        ("GET", admin + "/rollback/clients/{client_id}/inventory/{survey_id}"),
        ("POST", admin + "/rollback/clients/{client_id}/orders"),
        ("GET", admin + "/rollback/clients/{client_id}/orders/{request_id}"),
        ("GET", admin + "/rollback/clients/{client_id}/preparations"),
        ("POST", admin + "/rollback/clients/{client_id}/preparations"),
        ("POST", admin + "/rollback/clients/{client_id}/preparations/{operation_id}/cancel"),
        ("POST", admin + "/rollback/clients/{client_id}/preparations/{operation_id}/approve"),
        ("POST", admin + "/rollback/clients/{client_id}/preparations/{operation_id}/remote-prepare"),
        ("POST", admin + "/rollback/clients/{client_id}/preparations/{operation_id}/remote-authorize"),
        ("POST", admin + "/retention/clients/{client_id}/{operation_id}/abandon"),
        ("POST", admin + "/retention/clients/{client_id}/{operation_id}/recover-credential"),
        ("POST", admin + "/retention/clients/{client_id}/{operation_id}/remote-prepare"),
        ("POST", admin + "/retention/clients/{client_id}/{operation_id}/remote-authorize"),
    }
    assert {(method, path) for method, path in live if path == standard or path.startswith(standard + "/")} == {
        ("GET", standard + "/managed/clients/{client_id}/preview"),
        ("GET", standard + "/managed/availability"),
        ("POST", standard + "/managed"),
        ("GET", standard + "/managed/receipts/{request_id}"),
        ("GET", standard + "/managed/physical-acceptance/clients/{client_id}/preview"),
        ("POST", standard + "/managed/physical-acceptance"),
        ("POST", standard + "/qualification"),
        ("GET", standard + "/qualification/clients/{client_id}/preview"),
        ("GET", standard + "/local-repair/{deployment_id}/preview"),
        ("POST", standard + "/local-repair/{deployment_id}/acknowledge"),
    }
    for root in (admin, standard):
        assert {(method, path) for method, path in documented if path == root or path.startswith(root + "/")} == {
            (method, path) for method, path in live if path == root or path.startswith(root + "/")
        }
    assert not any(path.startswith("/api/clientflow/release-pilot-") for _, path in live)
    assert not any(path.startswith("/api/clientflow/release-pilot-") for path in paths)
    assert paths[admin]["get"]["operationId"].startswith("read_managed_release_administration_")
    checkpoint = paths[admin + "/live-browser-checkpoint/{client_id}"]
    assert set(checkpoint) == {"get"}
    operation = checkpoint["get"]
    assert operation["operationId"].startswith("live_browser_checkpoint_")
    assert operation.get("security") and "requestBody" not in operation
    assert "200" in operation["responses"]
    assert {(p["name"], p["in"], p["required"]) for p in operation["parameters"]} == {
        ("client_id", "path", True),
        ("challenge", "query", False),
    }
    history = paths[admin + "/live-browser-order-receipts/{client_id}"]
    assert set(history)=={"get"} and history["get"].get("security")
    assert "requestBody" not in history["get"]
    receipt = paths[admin + "/live-browser-receipt/{client_id}"]
    assert set(receipt) == {"post"}
    assert receipt["post"].get("security")
    schema = _resolve_ref(app.openapi(), _json_schema(receipt["post"]["requestBody"]["content"]))
    assert set(schema["properties"]) == set(schema["required"]) == {"report", "signature"}
    assert schema["additionalProperties"] is False
    direct = "/api/clients/{client_id}/clientflow-deployments"
    assert ("GET", direct) in live and ("GET", direct + "/active") in live
    assert ("POST", direct) not in live and "post" not in paths[direct]
    assert ("POST", "/api/clientflow-deployments/{deployment_id}/cancel") in live
    assert ("POST", "/api/clientflow-deployments/{deployment_id}/acknowledge-recovery") in live


def test_legacy_rollback_issuance_is_not_mounted_but_receipts_remain():
    live = set(_live_http_operations(app.routes))
    paths = app.openapi()["paths"]
    old = "/api/clients/{client_id}/clientflow-rollback-permits"
    assert ("POST", old) not in live
    assert old not in paths
    # Only the explicit authenticated managed execution routes are mounted.
    from service1.clientflow_managed_rollback_delivery import DELIVERY_PROTOCOL_RELEASED
    assert DELIVERY_PROTOCOL_RELEASED is False
    cancellation="/api/clientflow-update/managed-rollback/preparation/cancellation-receipt"
    assert ("POST",cancellation) in live and "post" in paths[cancellation]
    recovery="/api/clientflow-update/managed-rollback/recovery-credential-receipt"
    assert ("POST",recovery) in live and "post" in paths[recovery]
    execution = "/api/clientflow-update/managed-rollback/execution"
    assert {(method,path) for method,path in live if path.startswith(execution+"/")} == {
        ("POST",execution+"/grant"),("POST",execution+"/reconcile"),
        ("POST",execution+"/cleanup"),("POST",execution+"/close"),("POST",execution+"/expire")}
    assert all(path in paths for path in (execution+"/grant",execution+"/reconcile",execution+"/cleanup",execution+"/close",execution+"/expire"))
    assert not any(path.startswith("/api/clientflow/release-administration/rollback/")
                   and path.endswith(("/authorize", "/sign", "/execute")) for _, path in live)
    for path in ("/api/clientflow-rollback-permits/{permit_id}/revoke",
                 "/api/clientflow-update/rollback-permits/{permit_id}/events"):
        assert ("POST", path) in live and "post" in paths[path]


def test_rollback_remote_recovery_request_contract_is_exact():
    openapi = app.openapi()
    base = "/api/clientflow/release-administration/rollback/clients/{client_id}/preparations/{operation_id}"
    for suffix, expected in (("/remote-prepare", {"request_sha256"}),
                             ("/remote-authorize", {"request_sha256", "password", "confirmed"})):
        operation = openapi["paths"][base + suffix]["post"]
        schema = _resolve_ref(openapi, _json_schema(operation["requestBody"]["content"]))
        assert set(schema["properties"]) == expected
        assert set(schema["required"]) == expected
        assert schema["additionalProperties"] is False
        assert "200" in operation["responses"]


def test_managed_batch_routes_are_exact_and_receipts_are_read_only():
    openapi = app.openapi()
    admin = "/api/clientflow/release-administration/rollback/batches"
    forward = "/api/clientflow/standard-deployments/managed/receipts/{request_id}"
    schema = _resolve_ref(openapi, _json_schema(openapi["paths"][admin]["post"]["requestBody"]["content"]))
    fields = {"request_id", "expected_revision", "organization_scope", "targets", "password", "confirmed"}
    assert set(schema["properties"]) == set(schema["required"]) == fields
    assert schema["additionalProperties"] is False
    assert schema["properties"]["targets"]["maxItems"] == 4
    for path in (admin + "/{request_id}", forward):
        assert set(openapi["paths"][path]) == {"get"}
        assert "requestBody" not in openapi["paths"][path]["get"]
    from service1.clientflow_managed_rollback_delivery import DELIVERY_PROTOCOL_RELEASED
    assert DELIVERY_PROTOCOL_RELEASED is False


def test_batch_approval_requires_exact_proof_and_scope_contract():
    openapi = app.openapi()
    path = "/api/clientflow/release-administration/rollback/approval-batches"
    schema = _resolve_ref(openapi, _json_schema(openapi["paths"][path]["post"]["requestBody"]["content"]))
    fields = {"request_id", "expected_revision", "organization_scope", "targets", "password", "confirmed", "reason"}
    assert set(schema["properties"]) == set(schema["required"]) == fields
    assert schema["additionalProperties"] is False
    targets = schema["properties"]["targets"]
    assert targets["maxItems"] == 4
    target = _resolve_ref(openapi, targets["items"])
    expected = {"client_id", "expected_organization_id", "source_id", "target_id",
                "operation_id", "request_sha256", "proof_sha256"}
    assert set(target["properties"]) == set(target["required"]) == expected
    assert target["additionalProperties"] is False
    assert set(openapi["paths"][path + "/{request_id}"]) == {"get"}



def test_rollback_inventory_contract_cannot_request_installation():
    openapi = app.openapi()
    base = "/api/clientflow/release-administration/rollback/clients/{client_id}/inventory"
    assert set(openapi["paths"][base]) == {"post"}
    operation = openapi["paths"][base]["post"]
    schema = _resolve_ref(openapi, _json_schema(operation["requestBody"]["content"]))
    assert set(schema["properties"]) == set(schema["required"]) == {"survey_id"}
    assert schema["additionalProperties"] is False
    assert "200" in operation["responses"]
    receipt = openapi["paths"][base + "/{survey_id}"]
    assert set(receipt) == {"get"}
    assert "requestBody" not in receipt["get"]
    from service1.clientflow_managed_rollback_delivery import DELIVERY_PROTOCOL_RELEASED
    assert DELIVERY_PROTOCOL_RELEASED is False



def test_selected_rollback_order_has_single_confirmation_and_no_operator_source_override():
    openapi = app.openapi()
    path = "/api/clientflow/release-administration/rollback/clients/{client_id}/orders"
    assert set(openapi["paths"][path]) == {"post"}
    schema = _resolve_ref(openapi, _json_schema(openapi["paths"][path]["post"]["requestBody"]["content"]))
    fields = {"request_id", "survey_id", "source_id", "target_id", "expected_organization_id",
              "expected_revision", "reason", "password", "confirmed"}
    assert set(schema["properties"]) == set(schema["required"]) == fields
    assert schema["additionalProperties"] is False
    from service1.clientflow_selected_rollback import enabled
    assert enabled() is False



def test_server_rollback_artifact_is_separate_and_default_closed():
    from service1.clientflow_server_rollback_artifact import enabled
    path = "/api/clientflow-update/managed-rollback/artifacts/{operation_id}/{request_sha256}"
    assert set(app.openapi()["paths"][path]) == {"get"}
    assert enabled() is False
