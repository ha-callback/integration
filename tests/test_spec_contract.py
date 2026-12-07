"""Fail when the integration and spec/ (OpenAPI + AsyncAPI) drift apart."""

from __future__ import annotations

from pathlib import Path
import re

import yaml

ROOT = Path(__file__).parent.parent
SPEC = ROOT / "spec"
COMPONENT = ROOT / "custom_components" / "assist_call"


def _asyncapi_types(operation: str) -> set[str]:
    doc = yaml.safe_load((SPEC / "asyncapi.yaml").read_text())
    types = set()
    for ref in doc["operations"][operation]["messages"]:
        name = ref["$ref"].rsplit("/", 1)[-1]
        message = doc["channels"]["call"]["messages"][name]["$ref"].rsplit("/", 1)[-1]
        payload = doc["components"]["messages"][message]["payload"]
        if "properties" in payload:  # JSON message (binary ones have no type)
            types.add(payload["properties"]["type"]["const"])
    return types


def test_websocket_messages_match_asyncapi() -> None:
    code = (COMPONENT / "call.py").read_text()
    # Every message the server builds starts with {"type": "<name>"
    sent = set(re.findall(r'\{\s*"type":\s*"(\w+)"', code))
    # Every message it handles is compared as msg_type == "<name>"
    received = set(re.findall(r'msg_type == "(\w+)"', code))

    assert sent == _asyncapi_types("sendToPhone")
    assert received == _asyncapi_types("receiveFromPhone")


def test_http_paths_match_openapi() -> None:
    doc = yaml.safe_load((SPEC / "openapi.yaml").read_text())
    const = (COMPONENT / "const.py").read_text()
    urls = set(re.findall(r'^URL_\w+: Final = "([^"]+)"', const, re.M))
    assert urls == set(doc["paths"])


def test_device_registration_fields_match_openapi() -> None:
    doc = yaml.safe_load((SPEC / "openapi.yaml").read_text())
    schema = doc["components"]["schemas"]["DeviceRegistration"]
    http = (COMPONENT / "http.py").read_text()
    view = http[http.index("class DevicesView") : http.index("class DeviceView")]
    fields = set(re.findall(r'vol\.(?:Required|Optional)\("(\w+)"', view))
    required = set(re.findall(r'vol\.Required\("(\w+)"', view))

    assert fields == set(schema["properties"])
    assert required == set(schema["required"])
    platforms = re.search(r"^PLATFORMS = (\[[^\]]*\])", http, re.M)
    assert platforms is not None
    assert set(eval(platforms.group(1))) == set(schema["properties"]["platform"]["enum"])  # noqa: S307
