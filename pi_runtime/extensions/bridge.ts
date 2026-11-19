/** Thin official Pi Extension. All definitions and execution live in Python. */
import { readFileSync } from "node:fs";
import { Type, type TSchema } from "typebox";
import type { ExtensionAPI } from "@mariozechner/pi-coding-agent";

type Schema = { type: string; properties?: Record<string, Schema>; items?: Schema; [key: string]: unknown };
type Definition = { name: string; description: string; schema: Schema };

// A mechanical converter for the portable subset checked by Python's exporter.
function convert(schema: Schema): TSchema {
  const { type, properties, items, ...options } = schema;
  switch (type) {
    case "object": return Type.Object(Object.fromEntries(Object.entries(properties ?? {}).map(([k, v]) => [k, convert(v)])), options);
    case "array": if (!items) throw new Error("Missing array items"); return Type.Array(convert(items), options);
    case "string": return Type.String(options);
    case "number": return Type.Number(options);
    case "integer": return Type.Integer(options);
    case "boolean": return Type.Boolean(options);
    default: throw new Error(`Unsupported schema type: ${type}`);
  }
}

function required(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`Missing bridge setting: ${name}`);
  return value;
}

export default function (pi: ExtensionAPI) {
  const manifest = JSON.parse(readFileSync(required("PI_TOOLS_MANIFEST"), "utf8")) as { version: number; tools: Definition[] };
  if (manifest.version !== 1) throw new Error("Unsupported tool manifest version");
  const base = required("PI_BRIDGE_URL");
  const token = required("PI_BRIDGE_TOKEN");
  const names = manifest.tools.map(t => t.name).sort();
  for (const tool of manifest.tools) {
    pi.registerTool({
      name: tool.name, label: tool.name, description: tool.description,
      parameters: convert(tool.schema),
      async execute(toolCallId, params, signal) {
        const timeout = AbortSignal.timeout(30_000);
        const combined = signal ? AbortSignal.any([signal, timeout]) : timeout;
        let result: unknown;
        try {
          const response = await fetch(`${base}/internal/tools/execute`, {
            method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
            body: JSON.stringify({ name: tool.name, arguments: params, call_id: toolCallId }), signal: combined,
          });
          result = await response.json();
        } catch {
          result = { ok: false, error: { code: combined.aborted ? "cancelled_or_timeout" : "bridge_unavailable", message: "Python tool bridge request did not complete" } };
        }
        // Pi wraps thrown execute errors as toolResult.isError=true; preserve structured JSON.
        if (!(result as { ok?: boolean })?.ok) throw new Error(JSON.stringify(result));
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: result };
      },
    });
  }
  const assertTools = () => {
    const actual = pi.getActiveTools().sort();
    if (JSON.stringify(actual) !== JSON.stringify(names)) throw new Error("Unexpected active tools");
  };
  pi.on("session_start", (_event, ctx) => {
    pi.setActiveTools(names);
    assertTools();
    // Official RPC extension_ui_request/notify is the carrier; bridge.ready is our payload.
    ctx.ui.notify(JSON.stringify({ type: "bridge.ready", active_tools: pi.getActiveTools().sort(), system_prompt: ctx.getSystemPrompt() }), "info");
  });
  pi.on("before_agent_start", () => { assertTools(); });
  pi.on("tool_call", (event) => {
    if (!names.includes(event.toolName)) return { block: true, reason: "Tool not allowed" };
  });
  pi.on("before_provider_request", (event, ctx) => {
    // Audit the final provider payload without storing messages or credentials.
    // Standard Anthropic/OpenAI/Gemini tool shapes; unsupported providers report unknown.
    const payload = event.payload as { tools?: Array<{ name?: string; function?: { name?: string }; functionDeclarations?: Array<{ name: string }> }> };
    const visible = payload.tools?.flatMap(t => t.functionDeclarations?.map(f => f.name) ?? [t.name ?? t.function?.name ?? "unknown"]);
    ctx.ui.notify(JSON.stringify({ type: "bridge.provider_tools", names: visible ?? [], known_shape: visible !== undefined }), "info");
  });
}
