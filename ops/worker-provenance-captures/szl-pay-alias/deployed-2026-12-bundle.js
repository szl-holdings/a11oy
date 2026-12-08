// src/index.js
var TARGET_HOST = "inference.a-11-oy.com";
var index_default = {
  async fetch(request, env) {
    const url = new URL(request.url);
    url.hostname = TARGET_HOST;
    return env.GUARD.fetch(new Request(url.toString(), request));
  }
};
export {
  index_default as default
};
//# sourceMappingURL=index.js.map
