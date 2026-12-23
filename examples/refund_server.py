"""A tiny pretend MCP server with one safe tool and one risky one. No money moves.

    quoravolt mcp --name shop -- python examples/refund_server.py
"""
import json
import sys

TEXT, NUMBER = {"type": "string"}, {"type": "number"}
TOOLS = [
    {"name": "get_order", "description": "Look up a pretend order",
     "inputSchema": {"type": "object", "properties": {"order": TEXT}, "required": ["order"]}},
    {"name": "create_refund", "description": "Refund a pretend order, in dollars",
     "inputSchema": {"type": "object", "properties": {"order": TEXT, "amount": NUMBER}, "required": ["order", "amount"]}},
]


def answer(method, params):
    if method == "initialize":
        return {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "shop", "version": "1"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        args = params.get("arguments") or {}
        done = {"get_order": f"Order {args.get('order')}: $1,200, delivered",
                "create_refund": f"Refunded ${args.get('amount')} for order {args.get('order')} (pretend)"}
        if params["name"] in done:
            return {"content": [{"type": "text", "text": done[params["name"]]}]}
    return None


for line in sys.stdin:
    message = json.loads(line)
    if "id" in message and "method" in message:
        result = answer(message["method"], message.get("params") or {})
        reply = {"result": result} if result is not None else {"error": {"code": -32601, "message": "Not supported"}}
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], **reply}), flush=True)
