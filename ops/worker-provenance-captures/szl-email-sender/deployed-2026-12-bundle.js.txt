var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });

// src/index.mjs
import { EmailMessage } from "cloudflare:email";

// src/mime.mjs
var CRLF = "\r\n";
var BASE64_LINE = 76;
var ENCODED_WORD_BYTES = 45;
var MAX_ADDRESS_LENGTH = 254;
var MAX_SUBJECT_CHARS = 200;
var MAX_BODY_BYTES = 32 * 1024;
var LOCAL_PART = /^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$/;
var DOMAIN_LABEL = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
var HEADER_CONTROL = /[\u0000-\u001f\u007f-\u009f]/;
var PRINTABLE_ASCII = /^[ -~]*$/;
var MessageInputError = class extends Error {
  static {
    __name(this, "MessageInputError");
  }
  constructor(code) {
    super(code);
    this.name = "MessageInputError";
    this.code = code;
  }
};
function assertAddress(value, code = "invalid_address") {
  if (typeof value !== "string" || value.length === 0 || value.length > MAX_ADDRESS_LENGTH) {
    throw new MessageInputError(code);
  }
  const at = value.lastIndexOf("@");
  if (at <= 0 || at !== value.indexOf("@")) {
    throw new MessageInputError(code);
  }
  const local = value.slice(0, at);
  const domain = value.slice(at + 1);
  if (local.length > 64 || !LOCAL_PART.test(local)) {
    throw new MessageInputError(code);
  }
  const labels = domain.split(".");
  if (domain.length > 253 || labels.length < 2 || !labels.every((label) => DOMAIN_LABEL.test(label))) {
    throw new MessageInputError(code);
  }
  if (/^[0-9]+$/.test(labels[labels.length - 1])) {
    throw new MessageInputError(code);
  }
  return domain.toLowerCase();
}
__name(assertAddress, "assertAddress");
function assertSubject(value) {
  if (typeof value !== "string" || value.trim() === "" || !value.isWellFormed()) {
    throw new MessageInputError("invalid_subject");
  }
  if ([...value].length > MAX_SUBJECT_CHARS || HEADER_CONTROL.test(value)) {
    throw new MessageInputError("invalid_subject");
  }
  return value;
}
__name(assertSubject, "assertSubject");
function assertBody(value) {
  if (typeof value !== "string" || value.trim() === "" || !value.isWellFormed()) {
    throw new MessageInputError("invalid_body");
  }
  if (value.includes("\0") || new TextEncoder().encode(value).byteLength > MAX_BODY_BYTES) {
    throw new MessageInputError("invalid_body");
  }
  return value;
}
__name(assertBody, "assertBody");
function bytesToBase64(bytes) {
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 32768) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
  }
  return btoa(binary);
}
__name(bytesToBase64, "bytesToBase64");
function encodeHeaderText(text) {
  if (PRINTABLE_ASCII.test(text) && !text.includes("=?")) {
    return text;
  }
  const encoder = new TextEncoder();
  const words = [];
  let chunk = [];
  let chunkBytes = 0;
  for (const character of text) {
    const size = encoder.encode(character).byteLength;
    if (chunkBytes + size > ENCODED_WORD_BYTES) {
      words.push(chunk.join(""));
      chunk = [];
      chunkBytes = 0;
    }
    chunk.push(character);
    chunkBytes += size;
  }
  if (chunk.length > 0) {
    words.push(chunk.join(""));
  }
  return words.map((word) => `=?UTF-8?B?${bytesToBase64(encoder.encode(word))}?=`).join(`${CRLF} `);
}
__name(encodeHeaderText, "encodeHeaderText");
function encodeBody(text) {
  const normalized = text.replace(/\r\n?/g, "\n").split("\n").join(CRLF);
  const encoded = bytesToBase64(new TextEncoder().encode(normalized));
  const lines = [];
  for (let offset = 0; offset < encoded.length; offset += BASE64_LINE) {
    lines.push(encoded.slice(offset, offset + BASE64_LINE));
  }
  return lines.join(CRLF);
}
__name(encodeBody, "encodeBody");
function formatDate(date) {
  if (!(date instanceof Date) || Number.isNaN(date.getTime())) {
    throw new MessageInputError("invalid_date");
  }
  return date.toUTCString().replace(/ GMT$/, " +0000");
}
__name(formatDate, "formatDate");
function buildMimeMessage({ from, to, subject, body, date, messageId }) {
  const senderDomain = assertAddress(from, "invalid_from");
  assertAddress(to, "invalid_to");
  assertSubject(subject);
  assertBody(body);
  if (typeof messageId !== "string" || !/^[A-Za-z0-9-]{1,64}$/.test(messageId)) {
    throw new MessageInputError("invalid_message_id");
  }
  const headers = [
    `From: ${from}`,
    `To: ${to}`,
    `Subject: ${encodeHeaderText(subject)}`,
    `Date: ${formatDate(date)}`,
    `Message-ID: <${messageId}@${senderDomain}>`,
    "MIME-Version: 1.0",
    "Content-Type: text/plain; charset=utf-8",
    "Content-Transfer-Encoding: base64",
    "Auto-Submitted: auto-generated"
  ];
  return `${headers.join(CRLF)}${CRLF}${CRLF}${encodeBody(body)}${CRLF}`;
}
__name(buildMimeMessage, "buildMimeMessage");

// src/handler.mjs
var WORKER_NAME = "szl-email-sender";
var SENDER_DOMAIN = "a-11-oy.com";
var REVISION_PATH = "/.well-known/szl-worker-revision";
var SEND_PATHS = /* @__PURE__ */ new Set(["/send", "/"]);
var MAX_REQUEST_BYTES = 64 * 1024;
var MIN_SECRET_LENGTH = 32;
var REQUEST_FIELDS = /* @__PURE__ */ new Set(["to", "subject", "body"]);
var REVISION = /^[0-9a-f]{40}$/;
var BEARER = /^Bearer +([\x21-\x7e]+)$/i;
var PayloadTooLargeError = class extends Error {
  static {
    __name(this, "PayloadTooLargeError");
  }
};
function json(status, payload, extraHeaders = {}) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      ...extraHeaders
    }
  });
}
__name(json, "json");
function sourceRevision(env) {
  const value = env?.SOURCE_REVISION;
  return typeof value === "string" && REVISION.test(value) ? value : null;
}
__name(sourceRevision, "sourceRevision");
function secretRequirementMet(env) {
  const secret = env?.API_SECRET;
  return typeof secret === "string" && secret.length >= MIN_SECRET_LENGTH;
}
__name(secretRequirementMet, "secretRequirementMet");
function sendBindingCallable(env) {
  return Boolean(env?.SEND_EMAIL) && typeof env.SEND_EMAIL.send === "function";
}
__name(sendBindingCallable, "sendBindingCallable");
function senderAddress(env) {
  try {
    return assertAddress(env?.MAIL_FROM, "invalid_from") === SENDER_DOMAIN ? env.MAIL_FROM : null;
  } catch {
    return null;
  }
}
__name(senderAddress, "senderAddress");
function readinessChecks(env, EmailMessage2) {
  return {
    secret_requirement_met: secretRequirementMet(env),
    sender_valid: senderAddress(env) !== null,
    send_binding_callable: sendBindingCallable(env),
    email_message_available: typeof EmailMessage2 === "function"
  };
}
__name(readinessChecks, "readinessChecks");
function configuredSender(env) {
  if (!secretRequirementMet(env) || !sendBindingCallable(env)) {
    return null;
  }
  return senderAddress(env);
}
__name(configuredSender, "configuredSender");
async function sha256(value) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)));
}
__name(sha256, "sha256");
async function secretMatches(presented, expected) {
  const [left, right] = await Promise.all([sha256(presented), sha256(expected)]);
  if (typeof crypto.subtle.timingSafeEqual === "function") {
    return crypto.subtle.timingSafeEqual(left, right);
  }
  let difference = 0;
  for (let index = 0; index < left.length; index += 1) {
    difference |= left[index] ^ right[index];
  }
  return difference === 0;
}
__name(secretMatches, "secretMatches");
async function readBoundedText(request, maxBytes) {
  const declared = Number(request.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > maxBytes) {
    throw new PayloadTooLargeError();
  }
  if (!request.body) {
    return "";
  }
  const reader = request.body.getReader();
  const chunks = [];
  let received = 0;
  try {
    for (; ; ) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      received += value.byteLength;
      if (received > maxBytes) {
        await reader.cancel().catch(() => {
        });
        throw new PayloadTooLargeError();
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    throw new MessageInputError("invalid_encoding");
  }
}
__name(readBoundedText, "readBoundedText");
function isJson(contentType) {
  const mediaType = (contentType ?? "").split(";", 1)[0].trim().toLowerCase();
  return mediaType === "application/json";
}
__name(isJson, "isJson");
function parseSendRequest(text) {
  let payload;
  try {
    payload = JSON.parse(text);
  } catch {
    throw new MessageInputError("invalid_json");
  }
  if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
    throw new MessageInputError("invalid_json");
  }
  for (const key of Object.keys(payload)) {
    if (!REQUEST_FIELDS.has(key)) {
      throw new MessageInputError("unknown_field");
    }
  }
  for (const key of REQUEST_FIELDS) {
    if (!Object.hasOwn(payload, key)) {
      throw new MessageInputError("missing_field");
    }
  }
  return payload;
}
__name(parseSendRequest, "parseSendRequest");
async function handleRequest(request, env, { EmailMessage: EmailMessage2, now = /* @__PURE__ */ __name(() => /* @__PURE__ */ new Date(), "now"), newMessageId = /* @__PURE__ */ __name(() => crypto.randomUUID(), "newMessageId") } = {}) {
  const url = new URL(request.url);
  if (url.pathname === REVISION_PATH) {
    if (request.method !== "GET") {
      return json(405, { error: "method_not_allowed" }, { allow: "GET" });
    }
    const checks = readinessChecks(env, EmailMessage2);
    return json(200, {
      worker: WORKER_NAME,
      source_revision: sourceRevision(env),
      ready: Object.values(checks).every((value) => value === true),
      readiness_checks: checks
    });
  }
  if (!SEND_PATHS.has(url.pathname)) {
    return json(404, { error: "not_found" });
  }
  if (request.method !== "POST") {
    return json(405, { error: "method_not_allowed" }, { allow: "POST" });
  }
  const from = configuredSender(env);
  if (from === null || typeof EmailMessage2 !== "function") {
    console.error(JSON.stringify({ event: "email_sender_not_configured" }));
    return json(503, { error: "not_configured" });
  }
  const presented = BEARER.exec(request.headers.get("authorization") ?? "");
  if (!presented || !await secretMatches(presented[1], env.API_SECRET)) {
    return json(401, { error: "unauthorized" }, { "www-authenticate": "Bearer" });
  }
  if (!isJson(request.headers.get("content-type"))) {
    return json(415, { error: "unsupported_media_type" });
  }
  let payload;
  let raw;
  const messageId = newMessageId();
  try {
    payload = parseSendRequest(await readBoundedText(request, MAX_REQUEST_BYTES));
    raw = buildMimeMessage({
      from,
      to: payload.to,
      subject: payload.subject,
      body: payload.body,
      date: now(),
      messageId
    });
  } catch (error) {
    if (error instanceof PayloadTooLargeError) {
      return json(413, { error: "payload_too_large" });
    }
    if (error instanceof MessageInputError) {
      return json(400, { error: error.code });
    }
    throw error;
  }
  try {
    await env.SEND_EMAIL.send(new EmailMessage2(from, payload.to, raw));
  } catch (error) {
    console.error(
      JSON.stringify({
        event: "email_send_failed",
        error_class: error instanceof Error ? error.name : "UnknownError"
      })
    );
    return json(502, { error: "send_failed" });
  }
  console.log(JSON.stringify({ event: "email_sent", message_id: messageId }));
  return json(200, {
    success: true,
    to: payload.to,
    message_id: `<${messageId}@${SENDER_DOMAIN}>`
  });
}
__name(handleRequest, "handleRequest");

// src/index.mjs
var index_default = {
  fetch(request, env) {
    return handleRequest(request, env, { EmailMessage });
  }
};
export {
  index_default as default
};
//# sourceMappingURL=index.js.map

--b2617537b039d8d165cbd84522a3fbe2bc953984d2121f5e5aec5283c73e
Content-Disposition: form-data; name="index.js.map"; filename="index.js.map"
Content-Type: application/source-map

{"version":3,"file":"index.js","sources":["src/index.mjs","src/mime.mjs","src/handler.mjs"],"sourcesContent":["// SPDX-License-Identifier: Apache-2.0\n// (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173\n//\n// Runtime entry. `cloudflare:email` exists only in workerd, so all logic lives\n// in handler.mjs and receives the EmailMessage class by injection; Node tests\n// pass a recording stand-in and test/workerd/ runs this file in workerd.\n\nimport { EmailMessage } from \"cloudflare:email\";\n\nimport { handleRequest } from \"./handler.mjs\";\n\nexport default {\n  fetch(request, env) {\n    return handleRequest(request, env, { EmailMessage });\n  },\n};\n","// SPDX-License-Identifier: Apache-2.0\n// (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173\n//\n// RFC 5322 / RFC 2045 / RFC 2047 construction for one plain-text message.\n//\n// Every value that reaches a header is validated first: addresses must be a\n// single bare ASCII addr-spec and the subject must not contain CR, LF or any\n// other control character, so a caller cannot add headers (header injection)\n// or recipients. The body is UTF-8, CRLF-normalized and base64-encoded, so\n// every body line is short, has no bare CR or LF, and never starts with a dot.\n\nconst CRLF = \"\\r\\n\";\nconst BASE64_LINE = 76;\n// \"=?UTF-8?B?\" + \"?=\" is 12 characters; 45 bytes encode to 60 base64\n// characters, so every encoded-word stays within RFC 2047's 75-character cap.\nconst ENCODED_WORD_BYTES = 45;\n\nexport const MAX_ADDRESS_LENGTH = 254;\nexport const MAX_SUBJECT_CHARS = 200;\nexport const MAX_BODY_BYTES = 32 * 1024;\n\nconst LOCAL_PART = /^[A-Za-z0-9!#$%\u0026'*+/=?^_`{|}~-]+(?:\\.[A-Za-z0-9!#$%\u0026'*+/=?^_`{|}~-]+)*$/;\nconst DOMAIN_LABEL = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;\n// C0 controls, DEL and the C1 range never belong in a header value.\nconst HEADER_CONTROL = /[\\u0000-\\u001f\\u007f-\\u009f]/;\nconst PRINTABLE_ASCII = /^[ -~]*$/;\n\nexport class MessageInputError extends Error {\n  constructor(code) {\n    super(code);\n    this.name = \"MessageInputError\";\n    this.code = code;\n  }\n}\n\n/** Returns the lower-cased domain of a validated bare addr-spec, else throws. */\nexport function assertAddress(value, code = \"invalid_address\") {\n  if (typeof value !== \"string\" || value.length === 0 || value.length \u003e MAX_ADDRESS_LENGTH) {\n    throw new MessageInputError(code);\n  }\n  const at = value.lastIndexOf(\"@\");\n  if (at \u003c= 0 || at !== value.indexOf(\"@\")) {\n    throw new MessageInputError(code);\n  }\n  const local = value.slice(0, at);\n  const domain = value.slice(at + 1);\n  if (local.length \u003e 64 || !LOCAL_PART.test(local)) {\n    throw new MessageInputError(code);\n  }\n  const labels = domain.split(\".\");\n  if (domain.length \u003e 253 || labels.length \u003c 2 || !labels.every((label) =\u003e DOMAIN_LABEL.test(label))) {\n    throw new MessageInputError(code);\n  }\n  if (/^[0-9]+$/.test(labels[labels.length - 1])) {\n    throw new MessageInputError(code);\n  }\n  return domain.toLowerCase();\n}\n\nexport function assertSubject(value) {\n  if (typeof value !== \"string\" || value.trim() === \"\" || !value.isWellFormed()) {\n    throw new MessageInputError(\"invalid_subject\");\n  }\n  if ([...value].length \u003e MAX_SUBJECT_CHARS || HEADER_CONTROL.test(value)) {\n    throw new MessageInputError(\"invalid_subject\");\n  }\n  return value;\n}\n\nexport function assertBody(value) {\n  if (typeof value !== \"string\" || value.trim() === \"\" || !value.isWellFormed()) {\n    throw new MessageInputError(\"invalid_body\");\n  }\n  if (value.includes(\"\\u0000\") || new TextEncoder().encode(value).byteLength \u003e MAX_BODY_BYTES) {\n    throw new MessageInputError(\"invalid_body\");\n  }\n  return value;\n}\n\nfunction bytesToBase64(bytes) {\n  let binary = \"\";\n  for (let offset = 0; offset \u003c bytes.length; offset += 0x8000) {\n    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));\n  }\n  return btoa(binary);\n}\n\n/** RFC 2047 \"B\" encoded-words, split only on code-point boundaries. */\nexport function encodeHeaderText(text) {\n  if (PRINTABLE_ASCII.test(text) \u0026\u0026 !text.includes(\"=?\")) {\n    return text;\n  }\n  const encoder = new TextEncoder();\n  const words = [];\n  let chunk = [];\n  let chunkBytes = 0;\n  for (const character of text) {\n    const size = encoder.encode(character).byteLength;\n    if (chunkBytes + size \u003e ENCODED_WORD_BYTES) {\n      words.push(chunk.join(\"\"));\n      chunk = [];\n      chunkBytes = 0;\n    }\n    chunk.push(character);\n    chunkBytes += size;\n  }\n  if (chunk.length \u003e 0) {\n    words.push(chunk.join(\"\"));\n  }\n  return words\n    .map((word) =\u003e `=?UTF-8?B?${bytesToBase64(encoder.encode(word))}?=`)\n    .join(`${CRLF} `);\n}\n\nexport function encodeBody(text) {\n  const normalized = text.replace(/\\r\\n?/g, \"\\n\").split(\"\\n\").join(CRLF);\n  const encoded = bytesToBase64(new TextEncoder().encode(normalized));\n  const lines = [];\n  for (let offset = 0; offset \u003c encoded.length; offset += BASE64_LINE) {\n    lines.push(encoded.slice(offset, offset + BASE64_LINE));\n  }\n  return lines.join(CRLF);\n}\n\n/** RFC 5322 date-time in UTC, e.g. \"Fri, 06 Nov 2026 16:20:00 +0000\". */\nexport function formatDate(date) {\n  if (!(date instanceof Date) || Number.isNaN(date.getTime())) {\n    throw new MessageInputError(\"invalid_date\");\n  }\n  return date.toUTCString().replace(/ GMT$/, \" +0000\");\n}\n\n/**\n * Build the raw message handed to `new EmailMessage(from, to, raw)`.\n * The envelope sender and recipient must equal the From and To headers.\n */\nexport function buildMimeMessage({ from, to, subject, body, date, messageId }) {\n  const senderDomain = assertAddress(from, \"invalid_from\");\n  assertAddress(to, \"invalid_to\");\n  assertSubject(subject);\n  assertBody(body);\n  if (typeof messageId !== \"string\" || !/^[A-Za-z0-9-]{1,64}$/.test(messageId)) {\n    throw new MessageInputError(\"invalid_message_id\");\n  }\n  const headers = [\n    `From: ${from}`,\n    `To: ${to}`,\n    `Subject: ${encodeHeaderText(subject)}`,\n    `Date: ${formatDate(date)}`,\n    `Message-ID: \u003c${messageId}@${senderDomain}\u003e`,\n    \"MIME-Version: 1.0\",\n    \"Content-Type: text/plain; charset=utf-8\",\n    \"Content-Transfer-Encoding: base64\",\n    \"Auto-Submitted: auto-generated\",\n  ];\n  return `${headers.join(CRLF)}${CRLF}${CRLF}${encodeBody(body)}${CRLF}`;\n}\n","// SPDX-License-Identifier: Apache-2.0\n// (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173\n//\n// Server-to-server mail endpoint. No CORS: no estate browser caller exists, so\n// a browser can never be handed the bearer secret. Every failure is JSON.\n\nimport { MessageInputError, assertAddress, buildMimeMessage } from \"./mime.mjs\";\n\nexport const WORKER_NAME = \"szl-email-sender\";\n// Email Routing's send_email binding only signs mail for the zone it runs on.\nexport const SENDER_DOMAIN = \"a-11-oy.com\";\nexport const REVISION_PATH = \"/.well-known/szl-worker-revision\";\nexport const SEND_PATHS = new Set([\"/send\", \"/\"]);\nexport const MAX_REQUEST_BYTES = 64 * 1024;\nexport const MIN_SECRET_LENGTH = 32;\n\nconst REQUEST_FIELDS = new Set([\"to\", \"subject\", \"body\"]);\nconst REVISION = /^[0-9a-f]{40}$/;\nconst BEARER = /^Bearer +([\\x21-\\x7e]+)$/i;\n\nclass PayloadTooLargeError extends Error {}\n\nfunction json(status, payload, extraHeaders = {}) {\n  return new Response(JSON.stringify(payload), {\n    status,\n    headers: {\n      \"content-type\": \"application/json; charset=utf-8\",\n      \"cache-control\": \"no-store\",\n      \"x-content-type-options\": \"nosniff\",\n      ...extraHeaders,\n    },\n  });\n}\n\nfunction sourceRevision(env) {\n  const value = env?.SOURCE_REVISION;\n  return typeof value === \"string\" \u0026\u0026 REVISION.test(value) ? value : null;\n}\n\nfunction secretRequirementMet(env) {\n  const secret = env?.API_SECRET;\n  return typeof secret === \"string\" \u0026\u0026 secret.length \u003e= MIN_SECRET_LENGTH;\n}\n\nfunction sendBindingCallable(env) {\n  return Boolean(env?.SEND_EMAIL) \u0026\u0026 typeof env.SEND_EMAIL.send === \"function\";\n}\n\nfunction senderAddress(env) {\n  try {\n    return assertAddress(env?.MAIL_FROM, \"invalid_from\") === SENDER_DOMAIN ? env.MAIL_FROM : null;\n  } catch {\n    return null;\n  }\n}\n\n/** Fixed configuration predicates only; never return values, lengths, or digests. */\nfunction readinessChecks(env, EmailMessage) {\n  return {\n    secret_requirement_met: secretRequirementMet(env),\n    sender_valid: senderAddress(env) !== null,\n    send_binding_callable: sendBindingCallable(env),\n    email_message_available: typeof EmailMessage === \"function\",\n  };\n}\n\n/** Returns the validated sender address, or null when configuration is unusable. */\nexport function configuredSender(env) {\n  if (!secretRequirementMet(env) || !sendBindingCallable(env)) {\n    return null;\n  }\n  return senderAddress(env);\n}\n\nasync function sha256(value) {\n  return new Uint8Array(await crypto.subtle.digest(\"SHA-256\", new TextEncoder().encode(value)));\n}\n\n/**\n * Compares fixed-length SHA-256 digests so neither the content nor the length\n * of the configured secret influences timing.\n */\nexport async function secretMatches(presented, expected) {\n  const [left, right] = await Promise.all([sha256(presented), sha256(expected)]);\n  if (typeof crypto.subtle.timingSafeEqual === \"function\") {\n    return crypto.subtle.timingSafeEqual(left, right);\n  }\n  let difference = 0;\n  for (let index = 0; index \u003c left.length; index += 1) {\n    difference |= left[index] ^ right[index];\n  }\n  return difference === 0;\n}\n\nasync function readBoundedText(request, maxBytes) {\n  const declared = Number(request.headers.get(\"content-length\"));\n  if (Number.isFinite(declared) \u0026\u0026 declared \u003e maxBytes) {\n    throw new PayloadTooLargeError();\n  }\n  if (!request.body) {\n    return \"\";\n  }\n  const reader = request.body.getReader();\n  const chunks = [];\n  let received = 0;\n  try {\n    for (;;) {\n      const { done, value } = await reader.read();\n      if (done) {\n        break;\n      }\n      received += value.byteLength;\n      if (received \u003e maxBytes) {\n        await reader.cancel().catch(() =\u003e {});\n        throw new PayloadTooLargeError();\n      }\n      chunks.push(value);\n    }\n  } finally {\n    reader.releaseLock();\n  }\n  const bytes = new Uint8Array(received);\n  let offset = 0;\n  for (const chunk of chunks) {\n    bytes.set(chunk, offset);\n    offset += chunk.byteLength;\n  }\n  try {\n    return new TextDecoder(\"utf-8\", { fatal: true }).decode(bytes);\n  } catch {\n    throw new MessageInputError(\"invalid_encoding\");\n  }\n}\n\nfunction isJson(contentType) {\n  const mediaType = (contentType ?? \"\").split(\";\", 1)[0].trim().toLowerCase();\n  return mediaType === \"application/json\";\n}\n\nfunction parseSendRequest(text) {\n  let payload;\n  try {\n    payload = JSON.parse(text);\n  } catch {\n    throw new MessageInputError(\"invalid_json\");\n  }\n  if (payload === null || typeof payload !== \"object\" || Array.isArray(payload)) {\n    throw new MessageInputError(\"invalid_json\");\n  }\n  for (const key of Object.keys(payload)) {\n    if (!REQUEST_FIELDS.has(key)) {\n      throw new MessageInputError(\"unknown_field\");\n    }\n  }\n  for (const key of REQUEST_FIELDS) {\n    if (!Object.hasOwn(payload, key)) {\n      throw new MessageInputError(\"missing_field\");\n    }\n  }\n  return payload;\n}\n\nexport async function handleRequest(\n  request,\n  env,\n  { EmailMessage, now = () =\u003e new Date(), newMessageId = () =\u003e crypto.randomUUID() } = {},\n) {\n  const url = new URL(request.url);\n\n  if (url.pathname === REVISION_PATH) {\n    if (request.method !== \"GET\") {\n      return json(405, { error: \"method_not_allowed\" }, { allow: \"GET\" });\n    }\n    const checks = readinessChecks(env, EmailMessage);\n    return json(200, {\n      worker: WORKER_NAME,\n      source_revision: sourceRevision(env),\n      ready: Object.values(checks).every((value) =\u003e value === true),\n      readiness_checks: checks,\n    });\n  }\n  if (!SEND_PATHS.has(url.pathname)) {\n    return json(404, { error: \"not_found\" });\n  }\n  if (request.method !== \"POST\") {\n    return json(405, { error: \"method_not_allowed\" }, { allow: \"POST\" });\n  }\n\n  const from = configuredSender(env);\n  if (from === null || typeof EmailMessage !== \"function\") {\n    console.error(JSON.stringify({ event: \"email_sender_not_configured\" }));\n    return json(503, { error: \"not_configured\" });\n  }\n\n  const presented = BEARER.exec(request.headers.get(\"authorization\") ?? \"\");\n  if (!presented || !(await secretMatches(presented[1], env.API_SECRET))) {\n    return json(401, { error: \"unauthorized\" }, { \"www-authenticate\": \"Bearer\" });\n  }\n  if (!isJson(request.headers.get(\"content-type\"))) {\n    return json(415, { error: \"unsupported_media_type\" });\n  }\n\n  let payload;\n  let raw;\n  const messageId = newMessageId();\n  try {\n    payload = parseSendRequest(await readBoundedText(request, MAX_REQUEST_BYTES));\n    raw = buildMimeMessage({\n      from,\n      to: payload.to,\n      subject: payload.subject,\n      body: payload.body,\n      date: now(),\n      messageId,\n    });\n  } catch (error) {\n    if (error instanceof PayloadTooLargeError) {\n      return json(413, { error: \"payload_too_large\" });\n    }\n    if (error instanceof MessageInputError) {\n      return json(400, { error: error.code });\n    }\n    throw error;\n  }\n\n  try {\n    await env.SEND_EMAIL.send(new EmailMessage(from, payload.to, raw));\n  } catch (error) {\n    // The provider message can name the recipient; log only the class.\n    console.error(\n      JSON.stringify({\n        event: \"email_send_failed\",\n        error_class: error instanceof Error ? error.name : \"UnknownError\",\n      }),\n    );\n    return json(502, { error: \"send_failed\" });\n  }\n  console.log(JSON.stringify({ event: \"email_sent\", message_id: messageId }));\n  return json(200, {\n    success: true,\n    to: payload.to,\n    message_id: `\u003c${messageId}@${SENDER_DOMAIN}\u003e`,\n  });\n}\n"],"names":["EmailMessage"],"mappings":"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"}