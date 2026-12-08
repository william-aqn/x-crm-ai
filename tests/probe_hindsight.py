"""Check the actual running Hindsight MCP transport during release and restore."""
import json
import os
from urllib.request import Request, urlopen


def rpc(method, params):
    req = Request("http://127.0.0.1:8888/mcp/x-crm-ai/",
        json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    with urlopen(req, timeout=15) as response:
        data = response.read().decode()
        if response.headers.get_content_type() == "text/event-stream":
            data = next(line[5:].strip() for line in data.splitlines() if line.startswith("data:"))
    return json.loads(data)["result"]


if __name__ == "__main__":
    info = rpc("initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "release-check", "version": "1"},
                              "capabilities": {}})
    tools = {t["name"]: t for t in rpc("tools/list", {})["tools"]}
    catalog = {"catalog_search", "catalog_estimate", "site_reference"}
    # Owner-only site tools: present on this ChatGPT surface; site_apply is the only writing one.
    owner_read = {"site_lookup", "site_attach_image", "site_preview", "site_plan_status"}
    invites = {"prepare_bot_invitation", "send_bot_invitation"}
    hints = {name: tools[name].get("annotations") or {} for name in catalog | owner_read | invites | {"site_apply"} if name in tools}
    if (info["serverInfo"]["name"] != "hindsight-mcp-server"
            or not {"retain", "recall", "get_document", "save_file", "get_file", "get_agenda", "create_meeting",
                    "create_manager", "delete_manager", "save_deal", "handoff_lead", "refresh_customer_knowledge"} <= tools.keys()
            or not catalog | owner_read | invites | {"site_apply"} <= tools.keys()
            or any(not hints[name].get("readOnlyHint") for name in catalog | owner_read)
            or hints["site_apply"].get("readOnlyHint") or not hints["site_apply"].get("destructiveHint")
            or hints["prepare_bot_invitation"].get("destructiveHint")
            or not hints["send_bot_invitation"].get("destructiveHint") or not hints["send_bot_invitation"].get("idempotentHint")
            or tools["save_file"]["_meta"]["openai/fileParams"] != ["file"]
            or tools["site_attach_image"]["_meta"]["openai/fileParams"] != ["file"]):
        raise SystemExit("Hindsight MCP, file, catalogue or site owner tools missing.")
    settings = Request("http://127.0.0.1:8888/ext/settings/openai/memory",
                       headers={"Remote-User": os.getenv("MCP_OWNER", "owner")})
    with urlopen(settings, timeout=15) as response:
        if "Файлы в хранилище" not in response.read().decode():
            raise SystemExit("Owner memory statistics unavailable.")
