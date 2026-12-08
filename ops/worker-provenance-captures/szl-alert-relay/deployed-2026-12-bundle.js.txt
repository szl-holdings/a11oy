var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });

// src/index.mjs
var RELAY_HOST = "ntfy.a11oy.net";
var UPSTREAM_ORIGIN = "https://ntfy.sh";
var WORKER_NAME = "szl-alert-relay";
var REVISION_PATH = "/.well-known/szl-worker-revision";
var SOURCE_REVISION = /^[0-9a-f]{40}$/;
var MAX_JSON_BYTES = 64 * 1024;
var TOPIC_HASH_HEX_LENGTH = 60;
var ALLOWED_METHODS = /* @__PURE__ */ new Set(["GET", "HEAD", "POST", "PUT", "OPTIONS"]);
var BODYLESS_METHODS = /* @__PURE__ */ new Set(["GET", "HEAD"]);
var SUBSCRIPTION_SUFFIXES = /* @__PURE__ */ new Set(["json", "sse", "raw", "ws"]);
var PayloadTooLargeError = class extends Error {
  static {
    __name(this, "PayloadTooLargeError");
  }
};
function jsonError(status, error) {
  return Response.json(
    { error },
    {
      status,
      headers: {
        "cache-control": "no-store"
      }
    }
  );
}
__name(jsonError, "jsonError");
async function deriveTopic(pathname) {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(pathname)
  );
  const hex = [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return `szl_${hex.slice(0, TOPIC_HASH_HEX_LENGTH)}`;
}
__name(deriveTopic, "deriveTopic");
function splitSubscriptionPath(pathname, method) {
  if (!BODYLESS_METHODS.has(String(method).toUpperCase())) {
    return { topicPath: pathname, suffix: "" };
  }
  const finalSlash = pathname.lastIndexOf("/");
  if (finalSlash <= 0) {
    return { topicPath: pathname, suffix: "" };
  }
  const candidate = pathname.slice(finalSlash + 1).toLowerCase();
  if (!SUBSCRIPTION_SUFFIXES.has(candidate)) {
    return { topicPath: pathname, suffix: "" };
  }
  return {
    topicPath: pathname.slice(0, finalSlash),
    suffix: `/${candidate}`
  };
}
__name(splitSubscriptionPath, "splitSubscriptionPath");
async function toUpstreamUrl(requestUrl, method = "POST") {
  const incoming = new URL(requestUrl);
  const upstream = new URL(UPSTREAM_ORIGIN);
  if (incoming.pathname !== "/") {
    const { topicPath, suffix } = splitSubscriptionPath(incoming.pathname, method);
    upstream.pathname = `/${await deriveTopic(topicPath)}${suffix}`;
  }
  upstream.search = incoming.search;
  return upstream;
}
__name(toUpstreamUrl, "toUpstreamUrl");
async function readBoundedText(request, maxBytes) {
  const declaredLength = Number(request.headers.get("content-length"));
  if (Number.isFinite(declaredLength) && declaredLength > maxBytes) {
    throw new PayloadTooLargeError("declared body exceeds limit");
  }
  if (!request.body) {
    return "";
  }
  const reader = request.body.getReader();
  const chunks = [];
  let received = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      received += value.byteLength;
      if (received > maxBytes) {
        await reader.cancel("body exceeds limit").catch(() => {
        });
        throw new PayloadTooLargeError("streamed body exceeds limit");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const body = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(body);
}
__name(readBoundedText, "readBoundedText");
function sanitizedHeaders(source) {
  const headers = new Headers(source);
  for (const name of [
    "host",
    "cookie",
    "cf-connecting-ip",
    "cf-ipcountry",
    "cf-ray",
    "cf-visitor",
    "x-forwarded-for",
    "x-forwarded-proto"
  ]) {
    headers.delete(name);
  }
  return headers;
}
__name(sanitizedHeaders, "sanitizedHeaders");
function isJson(contentType) {
  const mediaType = (contentType || "").split(";", 1)[0].trim().toLowerCase();
  return mediaType === "application/json" || mediaType.endsWith("+json");
}
__name(isJson, "isJson");
async function buildUpstreamRequest(request, upstream) {
  const headers = sanitizedHeaders(request.headers);
  if (!BODYLESS_METHODS.has(request.method) && isJson(headers.get("content-type"))) {
    let rawBody;
    try {
      rawBody = await readBoundedText(request, MAX_JSON_BYTES);
    } catch (error) {
      if (error instanceof PayloadTooLargeError) {
        return jsonError(413, "payload_too_large");
      }
      throw error;
    }
    let payload;
    try {
      payload = JSON.parse(rawBody);
    } catch {
      return jsonError(400, "invalid_json");
    }
    let body = rawBody;
    if (payload !== null && typeof payload === "object" && !Array.isArray(payload) && Object.hasOwn(payload, "text")) {
      if (typeof payload.text !== "string" || payload.text.trim() === "") {
        return jsonError(422, "invalid_slack_text");
      }
      body = payload.text;
      headers.set("content-type", "text/plain; charset=utf-8");
    }
    headers.delete("content-length");
    return new Request(upstream, {
      method: request.method,
      headers,
      body,
      redirect: "manual"
    });
  }
  let forwarded = new Request(upstream, request);
  forwarded = new Request(forwarded, {
    headers,
    redirect: "manual"
  });
  return forwarded;
}
__name(buildUpstreamRequest, "buildUpstreamRequest");
function revisionResponse(request, env) {
  if (request.method !== "GET") {
    return new Response(null, {
      status: 405,
      headers: { allow: "GET", "cache-control": "no-store" }
    });
  }
  const value = env?.SOURCE_REVISION;
  return Response.json(
    {
      worker: WORKER_NAME,
      source_revision: typeof value === "string" && SOURCE_REVISION.test(value) ? value : null
    },
    { headers: { "cache-control": "no-store" } }
  );
}
__name(revisionResponse, "revisionResponse");
async function handleRequest(request, fetchImpl = fetch, env = {}) {
  const incoming = new URL(request.url);
  if (incoming.hostname.toLowerCase() !== RELAY_HOST) {
    return jsonError(421, "misdirected_request");
  }
  if (incoming.pathname === REVISION_PATH) {
    return revisionResponse(request, env);
  }
  if (!ALLOWED_METHODS.has(request.method)) {
    return new Response(null, {
      status: 405,
      headers: {
        allow: [...ALLOWED_METHODS].join(", "),
        "cache-control": "no-store"
      }
    });
  }
  if (!BODYLESS_METHODS.has(request.method) && incoming.pathname === "/") {
    return jsonError(404, "topic_required");
  }
  const upstream = await toUpstreamUrl(request.url, request.method);
  const outgoing = await buildUpstreamRequest(request, upstream);
  if (outgoing instanceof Response) {
    return outgoing;
  }
  try {
    const response = await fetchImpl(outgoing);
    return new Response(response.body, response);
  } catch (error) {
    console.error(
      JSON.stringify({
        event: "ntfy_relay_upstream_error",
        error_class: error instanceof Error ? error.name : "UnknownError"
      })
    );
    return jsonError(502, "upstream_unavailable");
  }
}
__name(handleRequest, "handleRequest");
var index_default = {
  async fetch(request, env) {
    return handleRequest(request, fetch, env);
  }
};
export {
  REVISION_PATH,
  index_default as default,
  handleRequest,
  toUpstreamUrl
};
//# sourceMappingURL=index.js.map

--dcd59e668eb85b2f3b5d5471d700a4414921e2c992fe7b4653aba9a93c2c
Content-Disposition: form-data; name="index.js.map"; filename="index.js.map"
Content-Type: application/source-map

{"version":3,"file":"index.js","sources":["src/index.mjs"],"sourcesContent":["const RELAY_HOST = \"ntfy.a11oy.net\";\nconst UPSTREAM_ORIGIN = \"https://ntfy.sh\";\nconst WORKER_NAME = \"szl-alert-relay\";\n// Reserved, read-only, never relayed: lets the deploy job prove which commit\n// is live. Every other path is still an opaque topic.\nexport const REVISION_PATH = \"/.well-known/szl-worker-revision\";\nconst SOURCE_REVISION = /^[0-9a-f]{40}$/;\nconst MAX_JSON_BYTES = 64 * 1024;\nconst TOPIC_HASH_HEX_LENGTH = 60;\nconst ALLOWED_METHODS = new Set([\"GET\", \"HEAD\", \"POST\", \"PUT\", \"OPTIONS\"]);\nconst BODYLESS_METHODS = new Set([\"GET\", \"HEAD\"]);\nconst SUBSCRIPTION_SUFFIXES = new Set([\"json\", \"sse\", \"raw\", \"ws\"]);\n\nclass PayloadTooLargeError extends Error {}\n\nfunction jsonError(status, error) {\n  return Response.json(\n    { error },\n    {\n      status,\n      headers: {\n        \"cache-control\": \"no-store\",\n      },\n    },\n  );\n}\n\nasync function deriveTopic(pathname) {\n  const digest = await crypto.subtle.digest(\n    \"SHA-256\",\n    new TextEncoder().encode(pathname),\n  );\n  const hex = [...new Uint8Array(digest)]\n    .map((byte) =\u003e byte.toString(16).padStart(2, \"0\"))\n    .join(\"\");\n  return `szl_${hex.slice(0, TOPIC_HASH_HEX_LENGTH)}`;\n}\n\nfunction splitSubscriptionPath(pathname, method) {\n  if (!BODYLESS_METHODS.has(String(method).toUpperCase())) {\n    return { topicPath: pathname, suffix: \"\" };\n  }\n  const finalSlash = pathname.lastIndexOf(\"/\");\n  if (finalSlash \u003c= 0) {\n    return { topicPath: pathname, suffix: \"\" };\n  }\n  const candidate = pathname.slice(finalSlash + 1).toLowerCase();\n  if (!SUBSCRIPTION_SUFFIXES.has(candidate)) {\n    return { topicPath: pathname, suffix: \"\" };\n  }\n  return {\n    topicPath: pathname.slice(0, finalSlash),\n    suffix: `/${candidate}`,\n  };\n}\n\nexport async function toUpstreamUrl(requestUrl, method = \"POST\") {\n  const incoming = new URL(requestUrl);\n  const upstream = new URL(UPSTREAM_ORIGIN);\n  if (incoming.pathname !== \"/\") {\n    const { topicPath, suffix } = splitSubscriptionPath(incoming.pathname, method);\n    upstream.pathname = `/${await deriveTopic(topicPath)}${suffix}`;\n  }\n  upstream.search = incoming.search;\n  return upstream;\n}\n\nasync function readBoundedText(request, maxBytes) {\n  const declaredLength = Number(request.headers.get(\"content-length\"));\n  if (Number.isFinite(declaredLength) \u0026\u0026 declaredLength \u003e maxBytes) {\n    throw new PayloadTooLargeError(\"declared body exceeds limit\");\n  }\n  if (!request.body) {\n    return \"\";\n  }\n\n  const reader = request.body.getReader();\n  const chunks = [];\n  let received = 0;\n  try {\n    while (true) {\n      const { done, value } = await reader.read();\n      if (done) {\n        break;\n      }\n      received += value.byteLength;\n      if (received \u003e maxBytes) {\n        await reader.cancel(\"body exceeds limit\").catch(() =\u003e {});\n        throw new PayloadTooLargeError(\"streamed body exceeds limit\");\n      }\n      chunks.push(value);\n    }\n  } finally {\n    reader.releaseLock();\n  }\n\n  const body = new Uint8Array(received);\n  let offset = 0;\n  for (const chunk of chunks) {\n    body.set(chunk, offset);\n    offset += chunk.byteLength;\n  }\n  return new TextDecoder().decode(body);\n}\n\nfunction sanitizedHeaders(source) {\n  const headers = new Headers(source);\n  for (const name of [\n    \"host\",\n    \"cookie\",\n    \"cf-connecting-ip\",\n    \"cf-ipcountry\",\n    \"cf-ray\",\n    \"cf-visitor\",\n    \"x-forwarded-for\",\n    \"x-forwarded-proto\",\n  ]) {\n    headers.delete(name);\n  }\n  return headers;\n}\n\nfunction isJson(contentType) {\n  const mediaType = (contentType || \"\").split(\";\", 1)[0].trim().toLowerCase();\n  return mediaType === \"application/json\" || mediaType.endsWith(\"+json\");\n}\n\nasync function buildUpstreamRequest(request, upstream) {\n  const headers = sanitizedHeaders(request.headers);\n  if (!BODYLESS_METHODS.has(request.method) \u0026\u0026 isJson(headers.get(\"content-type\"))) {\n    let rawBody;\n    try {\n      rawBody = await readBoundedText(request, MAX_JSON_BYTES);\n    } catch (error) {\n      if (error instanceof PayloadTooLargeError) {\n        return jsonError(413, \"payload_too_large\");\n      }\n      throw error;\n    }\n\n    let payload;\n    try {\n      payload = JSON.parse(rawBody);\n    } catch {\n      return jsonError(400, \"invalid_json\");\n    }\n\n    let body = rawBody;\n    if (\n      payload !== null \u0026\u0026\n      typeof payload === \"object\" \u0026\u0026\n      !Array.isArray(payload) \u0026\u0026\n      Object.hasOwn(payload, \"text\")\n    ) {\n      if (typeof payload.text !== \"string\" || payload.text.trim() === \"\") {\n        return jsonError(422, \"invalid_slack_text\");\n      }\n      body = payload.text;\n      headers.set(\"content-type\", \"text/plain; charset=utf-8\");\n    }\n    headers.delete(\"content-length\");\n    return new Request(upstream, {\n      method: request.method,\n      headers,\n      body,\n      redirect: \"manual\",\n    });\n  }\n\n  let forwarded = new Request(upstream, request);\n  forwarded = new Request(forwarded, {\n    headers,\n    redirect: \"manual\",\n  });\n  return forwarded;\n}\n\nfunction revisionResponse(request, env) {\n  if (request.method !== \"GET\") {\n    return new Response(null, {\n      status: 405,\n      headers: { allow: \"GET\", \"cache-control\": \"no-store\" },\n    });\n  }\n  const value = env?.SOURCE_REVISION;\n  return Response.json(\n    {\n      worker: WORKER_NAME,\n      source_revision:\n        typeof value === \"string\" \u0026\u0026 SOURCE_REVISION.test(value) ? value : null,\n    },\n    { headers: { \"cache-control\": \"no-store\" } },\n  );\n}\n\nexport async function handleRequest(request, fetchImpl = fetch, env = {}) {\n  const incoming = new URL(request.url);\n  if (incoming.hostname.toLowerCase() !== RELAY_HOST) {\n    return jsonError(421, \"misdirected_request\");\n  }\n  if (incoming.pathname === REVISION_PATH) {\n    return revisionResponse(request, env);\n  }\n  if (!ALLOWED_METHODS.has(request.method)) {\n    return new Response(null, {\n      status: 405,\n      headers: {\n        allow: [...ALLOWED_METHODS].join(\", \"),\n        \"cache-control\": \"no-store\",\n      },\n    });\n  }\n  if (!BODYLESS_METHODS.has(request.method) \u0026\u0026 incoming.pathname === \"/\") {\n    return jsonError(404, \"topic_required\");\n  }\n\n  const upstream = await toUpstreamUrl(request.url, request.method);\n  const outgoing = await buildUpstreamRequest(request, upstream);\n  if (outgoing instanceof Response) {\n    return outgoing;\n  }\n\n  try {\n    const response = await fetchImpl(outgoing);\n    return new Response(response.body, response);\n  } catch (error) {\n    console.error(\n      JSON.stringify({\n        event: \"ntfy_relay_upstream_error\",\n        error_class: error instanceof Error ? error.name : \"UnknownError\",\n      }),\n    );\n    return jsonError(502, \"upstream_unavailable\");\n  }\n}\n\nexport default {\n  async fetch(request, env) {\n    return handleRequest(request, fetch, env);\n  },\n};\n"],"names":[],"mappings":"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"}