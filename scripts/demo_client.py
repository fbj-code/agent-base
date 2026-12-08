#!/usr/bin/env python3
"""Real-model walkthrough. `begin`, restart the server, then `resume`."""

import argparse
import json
import os
import uuid
from pathlib import Path

import httpx
from dotenv import load_dotenv


def main():
    project_root = Path(__file__).resolve().parent.parent
    load_dotenv(project_root / "settings/.env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["begin", "resume"])
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default=os.environ.get("API_TOKEN"))
    parser.add_argument("--state", type=Path, default=project_root / "var/demo-client.json")
    args = parser.parse_args()
    if not args.token:
        parser.error("Set API_TOKEN or supply --token (a key from API_TOKENS_JSON)")
    with httpx.Client(
        base_url=args.url, headers={"Authorization": f"Bearer {args.token}"}, timeout=300
    ) as client:

        def request(method, path, body=None):
            response = client.request(method, path, json=body)
            response.raise_for_status()
            return response.json()

        def run(path, payload):
            operation = request("POST", path, payload)
            print("run:", operation["id"])
            events = []
            with client.stream("GET", f"/api/runs/{operation['id']}/events") as response:
                response.raise_for_status()
                event, data, cursor = "", [], ""
                for line in response.iter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        data.append(line[6:])
                    elif line.startswith("id: "):
                        cursor = line[4:]
                    elif line == "" and data:
                        value = json.loads("\n".join(data))
                        events.append((event, value))
                        print(cursor, event, json.dumps(value, ensure_ascii=False))
                        event, data = "", []
            final = request("GET", f"/api/runs/{operation['id']}")
            if final["status"] != "succeeded":
                raise RuntimeError(final)
            return events

        if args.phase == "begin":
            marker = uuid.uuid4().hex[:12]
            session = request("POST", "/api/sessions", {"auto_compaction": True})
            sid = session["id"]
            args.state.parent.mkdir(parents=True, exist_ok=True)
            args.state.write_text(json.dumps({"session_id": sid, "marker": marker}))
            args.state.chmod(0o600)
            prefix = f"/api/sessions/{sid}"
            print("session:", sid)
            run(
                prefix + "/messages",
                {"message": f"Remember this demonstration marker: {marker}. Reply briefly."},
            )
            events = run(
                prefix + "/messages",
                {"message": "Call demo_echo with text hello and report its result."},
            )
            if not any(
                name == "tool.finished"
                and value.get("tool_name") == "demo_echo"
                and value.get("status") == "succeeded"
                for name, value in events
            ):
                raise RuntimeError("No successful demo_echo call; inspect events and rerun the tool prompt")
            run(
                prefix + "/messages",
                {
                    "message": "What demonstration marker did I ask you to remember, and what did demo_echo return?"
                },
            )
            run(
                prefix + "/compact",
                {"instructions": "Preserve the demonstration marker and echo result."},
            )
            print(
                f"Restart the ASGI server with the same data directories, then run: ./scripts/demo.sh resume --state {args.state}"
            )
        else:
            state = json.loads(args.state.read_text())
            prefix = f"/api/sessions/{state['session_id']}"
            print("restored:", request("POST", prefix + "/restore", {}))
            run(
                prefix + "/messages",
                {
                    "message": "Continue our earlier conversation: what was the demonstration marker and the demo_echo result?"
                },
            )
            print("Expected marker:", state["marker"])


if __name__ == "__main__":
    main()
