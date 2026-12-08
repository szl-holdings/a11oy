var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });

// node_modules/@cloudflare/containers/dist/lib/helpers.js
function generateId(length = 9) {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  const bytes = new Uint8Array(length);
  crypto.getRandomValues(bytes);
  let result = "";
  for (let i = 0; i < length; i++) {
    result += alphabet[bytes[i] % alphabet.length];
  }
  return result;
}
__name(generateId, "generateId");
function parseTimeExpression(timeExpression) {
  if (typeof timeExpression === "number") {
    return timeExpression;
  }
  if (typeof timeExpression === "string") {
    const match = timeExpression.match(/^(\d+)([smh])$/);
    if (!match) {
      throw new Error(`invalid time expression ${timeExpression}`);
    }
    const value = parseInt(match[1]);
    const unit = match[2];
    switch (unit) {
      case "s":
        return value;
      case "m":
        return value * 60;
      case "h":
        return value * 60 * 60;
      default:
        throw new Error(`unknown time unit ${unit}`);
    }
  }
  throw new Error(`invalid type for a time expression: ${typeof timeExpression}`);
}
__name(parseTimeExpression, "parseTimeExpression");

// node_modules/@cloudflare/containers/dist/lib/container.js
import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";
var NO_CONTAINER_INSTANCE_ERROR = "there is no container instance that can be provided to this durable object";
var RATE_LIMITED_ERROR = "you are requesting too many containers per second";
var RUNTIME_SIGNALLED_ERROR = "runtime signalled the container to exit:";
var UNEXPECTED_EXIT_ERROR = "container exited with unexpected exit code:";
var NOT_LISTENING_ERROR = "the container is not listening";
var CONTAINER_STATE_KEY = "__CF_CONTAINER_STATE";
var OUTBOUND_CONFIGURATION_KEY = "OUTBOUND_CONFIGURATION";
var MAX_ALARM_RETRIES = 3;
var PING_TIMEOUT_MS = 5e3;
var DEFAULT_SLEEP_AFTER = "10m";
var INSTANCE_POLL_INTERVAL_MS = 300;
var TIMEOUT_TO_GET_CONTAINER_MS = 8e3;
var TIMEOUT_TO_GET_PORTS_MS = 2e4;
var FALLBACK_PORT_TO_CHECK = 33;
var outboundHandlersRegistry = /* @__PURE__ */ new Map();
var defaultOutboundHandlerNameRegistry = /* @__PURE__ */ new Map();
var outboundByHostRegistry = /* @__PURE__ */ new Map();
var signalToNumbers = {
  SIGINT: 2,
  SIGTERM: 15,
  SIGKILL: 9
};
function isErrorOfType(e, matchingString) {
  const errorString = e instanceof Error ? e.message : String(e);
  return errorString.toLowerCase().includes(matchingString);
}
__name(isErrorOfType, "isErrorOfType");
var isNoInstanceError = /* @__PURE__ */ __name((error) => isErrorOfType(error, NO_CONTAINER_INSTANCE_ERROR), "isNoInstanceError");
var isRateLimitedError = /* @__PURE__ */ __name((error) => isErrorOfType(error, RATE_LIMITED_ERROR), "isRateLimitedError");
var isRuntimeSignalledError = /* @__PURE__ */ __name((error) => isErrorOfType(error, RUNTIME_SIGNALLED_ERROR), "isRuntimeSignalledError");
var isNotListeningError = /* @__PURE__ */ __name((error) => isErrorOfType(error, NOT_LISTENING_ERROR), "isNotListeningError");
var isContainerExitNonZeroError = /* @__PURE__ */ __name((error) => isErrorOfType(error, UNEXPECTED_EXIT_ERROR), "isContainerExitNonZeroError");
function getExitCodeFromError(error) {
  if (!(error instanceof Error)) {
    return null;
  }
  if (isRuntimeSignalledError(error)) {
    return +error.message.toLowerCase().slice(error.message.toLowerCase().indexOf(RUNTIME_SIGNALLED_ERROR) + RUNTIME_SIGNALLED_ERROR.length + 1);
  }
  if (isContainerExitNonZeroError(error)) {
    return +error.message.toLowerCase().slice(error.message.toLowerCase().indexOf(UNEXPECTED_EXIT_ERROR) + UNEXPECTED_EXIT_ERROR.length + 1);
  }
  return null;
}
__name(getExitCodeFromError, "getExitCodeFromError");
function addTimeoutSignal(existingSignal, timeoutMs) {
  const controller = new AbortController();
  if (existingSignal?.aborted) {
    controller.abort();
    return controller.signal;
  }
  existingSignal?.addEventListener("abort", () => controller.abort());
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  controller.signal.addEventListener("abort", () => clearTimeout(timeoutId));
  return controller.signal;
}
__name(addTimeoutSignal, "addTimeoutSignal");
var ContainerState = class {
  static {
    __name(this, "ContainerState");
  }
  storage;
  status;
  constructor(storage) {
    this.storage = storage;
  }
  async setRunning() {
    await this.setStatusAndupdate("running");
  }
  async setHealthy() {
    await this.setStatusAndupdate("healthy");
  }
  async setStopping() {
    await this.setStatusAndupdate("stopping");
  }
  async setStopped() {
    await this.setStatusAndupdate("stopped");
  }
  async setStoppedIfUnchanged(previousState) {
    if (this.status !== previousState) {
      return;
    }
    await this.setStopped();
  }
  async setStoppedWithCode(exitCode) {
    this.status = { status: "stopped_with_code", lastChange: Date.now(), exitCode };
    await this.update();
  }
  async getState() {
    if (!this.status) {
      const state = await this.storage.get(CONTAINER_STATE_KEY);
      if (!state) {
        this.status = {
          status: "stopped",
          lastChange: Date.now()
        };
        await this.update();
      } else {
        this.status = state;
      }
    }
    return this.status;
  }
  async setStatusAndupdate(status) {
    this.status = { status, lastChange: Date.now() };
    await this.update();
  }
  async update() {
    if (!this.status)
      throw new Error("status should be init");
    await this.storage.put(CONTAINER_STATE_KEY, this.status);
  }
};
var Container = class extends DurableObject {
  static {
    __name(this, "Container");
  }
  static get outboundByHost() {
    return outboundByHostRegistry.get(this.name);
  }
  static set outboundByHost(handlers) {
    outboundByHostRegistry.set(this.name, handlers);
  }
  static get outboundHandlers() {
    return outboundHandlersRegistry.get(this.name);
  }
  static set outboundHandlers(handlers) {
    const existing = outboundHandlersRegistry.get(this.name) ?? {};
    outboundHandlersRegistry.set(this.name, { ...existing, ...handlers });
  }
  static get outbound() {
    const handlerName = defaultOutboundHandlerNameRegistry.get(this.name);
    if (!handlerName)
      return void 0;
    return outboundHandlersRegistry.get(this.name)?.[handlerName];
  }
  static set outbound(handler) {
    const key = "__outbound__";
    const existing = outboundHandlersRegistry.get(this.name) ?? {};
    outboundHandlersRegistry.set(this.name, { ...existing, [key]: handler });
    defaultOutboundHandlerNameRegistry.set(this.name, key);
  }
  static get outboundProxies() {
    return this.outboundHandlers;
  }
  static set outboundProxies(handlers) {
    this.outboundHandlers = handlers;
  }
  static get outboundProxy() {
    return this.outbound;
  }
  static set outboundProxy(handler) {
    this.outbound = handler;
  }
  // =========================
  //     Public Attributes
  // =========================
  // Default port for the container (undefined means no default port)
  defaultPort;
  // Required ports that should be checked for availability during container startup
  // Override this in your subclass to specify ports that must be ready
  requiredPorts;
  // Timeout after which the container will sleep if no activity
  // The signal sent to the container by default is a SIGTERM.
  // The container won't get a SIGKILL if this threshold is triggered.
  sleepAfter = DEFAULT_SLEEP_AFTER;
  // Container configuration properties
  // Set these properties directly in your container instance
  envVars = {};
  entrypoint;
  enableInternet = true;
  labels = {};
  // When true, outbound HTTPS traffic from the container will be intercepted.
  // The container must trust /etc/cloudflare/certs/cloudflare-containers-ca.crt
  interceptHttps = false;
  // Hosts that are allowed to access the internet, even when enableInternet is false.
  // Useful for allowing specific domains on a per-host basis.
  allowedHosts;
  // Hosts that are denied internet access, even when enableInternet is true.
  // Also blocks hosts from being handled by the catch-all outbound handler.
  deniedHosts;
  // pingEndpoint is the host and path value that the class will use to send a request to the container and check if the
  // instance is ready.
  //
  // The user does not have to implement this route by any means,
  // but it's still useful if you want to control the path that
  // the Container class uses to send HTTP requests to.
  pingEndpoint = "ping";
  applyOutboundInterceptionPromise = Promise.resolve();
  usingInterception = false;
  // =========================
  //     PUBLIC INTERFACE
  // =========================
  constructor(ctx, env, options) {
    super(ctx, env);
    if (ctx.container === void 0) {
      throw new Error("Containers have not been enabled for this Durable Object class. Have you correctly setup your Wrangler config? More info: https://developers.cloudflare.com/containers/get-started/#configuration");
    }
    this.state = new ContainerState(this.ctx.storage);
    const persistedOutboundConfiguration = this.restoreOutboundConfiguration();
    this.ctx.blockConcurrencyWhile(async () => {
      await this.scheduleNextAlarm();
      this.renewActivityTimeout();
      const ctor = this.constructor;
      if (persistedOutboundConfiguration !== void 0 || ctor.outboundByHost !== void 0 || ctor.outbound !== void 0 || ctor.outboundHandlers !== void 0 || this.effectiveAllowedHosts !== void 0 || this.effectiveDeniedHosts !== void 0) {
        this.usingInterception = true;
      }
      if (this.container.running) {
        this.applyOutboundInterceptionPromise = this.applyOutboundInterception();
      }
    });
    this.container = ctx.container;
    if (options) {
      if (options.defaultPort !== void 0)
        this.defaultPort = options.defaultPort;
      if (options.sleepAfter !== void 0)
        this.sleepAfter = options.sleepAfter;
      if (options.envVars !== void 0)
        this.envVars = options.envVars;
      if (options.entrypoint !== void 0)
        this.entrypoint = options.entrypoint;
      if (options.enableInternet !== void 0)
        this.enableInternet = options.enableInternet;
    }
    this.sql`
      CREATE TABLE IF NOT EXISTS container_schedules (
        id TEXT PRIMARY KEY NOT NULL DEFAULT (randomblob(9)),
        callback TEXT NOT NULL,
        payload TEXT,
        type TEXT NOT NULL CHECK(type IN ('scheduled', 'delayed')),
        time INTEGER NOT NULL,
        delayInSeconds INTEGER,
        created_at INTEGER DEFAULT (unixepoch())
      )
    `;
    if (this.container.running) {
      this.monitor = this.container.monitor();
      this.setupMonitorCallbacks();
    }
  }
  /**
   * Gets the current state of the container
   * @returns Promise<State>
   */
  async getState() {
    return { ...await this.state.getState() };
  }
  // ====================================
  //     OUTBOUND INTERCEPTION CONFIG
  // ====================================
  /**
   * Set the catch-all outbound handler to a named method from `outboundHandlers`.
   * Overrides the default `outbound` at runtime via ContainerProxy props.
   *
   * @param methodName - Name of a method defined in `static outboundHandlers`
   * @param params - Optional params passed to the handler as `ctx.params`
   * @throws Error if the method name is not found in `outboundHandlers`
   */
  async setOutboundHandler(methodName, ...paramsArg) {
    this.validateOutboundHandlerMethodName(methodName);
    this.outboundHandlerOverride = paramsArg.length === 0 ? { method: methodName } : { method: methodName, params: paramsArg[0] };
    await this.refreshOutboundInterception();
  }
  /**
   * Add or override a hostname-specific outbound handler at runtime,
   * referencing a named method from `outboundHandlers`.
   * Overrides any matching entry in `static outboundByHost` for this hostname.
   *
   * @param hostname - The hostname or ip:port to intercept (e.g. `'google.com'`)
   * @param methodName - Name of a method defined in `static outboundHandlers`
   * @param params - Optional params passed to the handler as `ctx.params`
   * @throws Error if the method name is not found in `outboundHandlers`
   */
  async setOutboundByHost(hostname, methodName, ...paramsArg) {
    this.validateOutboundHandlerMethodName(methodName);
    this.outboundByHostOverrides[hostname] = paramsArg.length === 0 ? { method: methodName } : { method: methodName, params: paramsArg[0] };
    await this.refreshOutboundInterception();
  }
  /**
   * Remove a runtime hostname override added via `setOutboundByHost`.
   * The default handler from `static outboundByHost` (if any) will be used again.
   *
   * @param hostname - The hostname or ip:port to stop overriding
   */
  async removeOutboundByHost(hostname) {
    delete this.outboundByHostOverrides[hostname];
    await this.refreshOutboundInterception();
  }
  /**
   * Replace all runtime hostname overrides at once.
   * Each value may be either a method name or an object with `method` and `params`.
   *
   * @param handlers - Record mapping hostnames to handler configs in `outboundHandlers`
   * @throws Error if any method name is not found in `outboundHandlers`
   */
  async setOutboundByHosts(handlers) {
    for (const handler of Object.values(handlers)) {
      const methodName = typeof handler === "string" ? handler : handler.method;
      this.validateOutboundHandlerMethodName(methodName);
    }
    this.outboundByHostOverrides = Object.fromEntries(Object.entries(handlers).map(([hostname, handler]) => [
      hostname,
      typeof handler === "string" ? { method: handler } : handler
    ]));
    await this.refreshOutboundInterception();
  }
  // ====================================
  //     ALLOWED / DENIED HOSTS CONFIG
  // ====================================
  /**
   * Replace all allowed hosts at runtime.
   * Allowed hosts get internet access even when `enableInternet` is false.
   *
   * @param hosts - Array of hostnames to allow (e.g. `['api.stripe.com', 'example.com']`)
   */
  async setAllowedHosts(hosts) {
    this.allowedHostsOverride = [...hosts];
    this.usingInterception = true;
    await this.refreshOutboundInterception();
  }
  /**
   * Replace all denied hosts at runtime.
   * Denied hosts are blocked unconditionally, even when `enableInternet` is true
   * or a catch-all outbound handler is set.
   *
   * @param hosts - Array of hostnames to deny (e.g. `['evil.com', 'blocked.org']`)
   */
  async setDeniedHosts(hosts) {
    this.deniedHostsOverride = [...hosts];
    this.usingInterception = true;
    await this.refreshOutboundInterception();
  }
  /**
   * Add a single hostname to the allowed hosts list at runtime.
   *
   * @param hostname - The hostname to allow (e.g. `'api.stripe.com'`)
   */
  async allowHost(hostname) {
    const effective = this.effectiveAllowedHosts ?? [];
    if (!effective.includes(hostname)) {
      this.allowedHostsOverride = [...effective, hostname];
    }
    this.usingInterception = true;
    await this.refreshOutboundInterception();
  }
  /**
   * Add a single hostname to the denied hosts list at runtime.
   *
   * @param hostname - The hostname to deny (e.g. `'evil.com'`)
   */
  async denyHost(hostname) {
    const effective = this.effectiveDeniedHosts ?? [];
    if (!effective.includes(hostname)) {
      this.deniedHostsOverride = [...effective, hostname];
    }
    this.usingInterception = true;
    await this.refreshOutboundInterception();
  }
  /**
   * Remove a hostname from the allowed hosts list.
   *
   * @param hostname - The hostname to remove from the allow list
   */
  async removeAllowedHost(hostname) {
    this.allowedHostsOverride = (this.effectiveAllowedHosts ?? []).filter((h) => h !== hostname);
    await this.refreshOutboundInterception();
  }
  /**
   * Remove a hostname from the denied hosts list.
   *
   * @param hostname - The hostname to remove from the deny list
   */
  async removeDeniedHost(hostname) {
    this.deniedHostsOverride = (this.effectiveDeniedHosts ?? []).filter((h) => h !== hostname);
    await this.refreshOutboundInterception();
  }
  // ==========================
  //     CONTAINER STARTING
  // ==========================
  /**
   * Start the container if it's not running and set up monitoring and lifecycle hooks,
   * without waiting for ports to be ready.
   *
   * It will automatically retry if the container fails to start, using the specified waitOptions
   *
   *
   * @example
   * await this.start({
   *   envVars: { DEBUG: 'true', NODE_ENV: 'development' },
   *   entrypoint: ['npm', 'run', 'dev'],
   *   enableInternet: false,
   *   labels: { tenant: 'acme', env: 'prod' },
   * });
   *
   * @param startOptions - Override `envVars`, `entrypoint`, `enableInternet` and `labels` on a per-instance basis
   * @param waitOptions - Optional wait configuration with abort signal for cancellation. Default ~8s timeout.
   * @returns A promise that resolves when the container start command has been issued
   * @throws Error if no container context is available or if all start attempts fail
   */
  async start(startOptions, waitOptions) {
    const portToCheck = waitOptions?.portToCheck ?? this.defaultPort ?? (this.requiredPorts ? this.requiredPorts[0] : FALLBACK_PORT_TO_CHECK);
    const pollInterval = waitOptions?.waitInterval ?? INSTANCE_POLL_INTERVAL_MS;
    await this.startContainerIfNotRunning({
      signal: waitOptions?.signal,
      waitInterval: pollInterval,
      retries: waitOptions?.retries ?? Math.ceil(TIMEOUT_TO_GET_CONTAINER_MS / pollInterval),
      portToCheck
    }, startOptions);
    this.setupMonitorCallbacks();
    await this.ctx.blockConcurrencyWhile(async () => {
      await this.onStart();
    });
  }
  async startAndWaitForPorts(portsOrArgs, cancellationOptions, startOptions) {
    let ports;
    let resolvedCancellationOptions;
    let resolvedStartOptions;
    if (typeof portsOrArgs === "object" && portsOrArgs !== null && !Array.isArray(portsOrArgs)) {
      ports = portsOrArgs.ports;
      resolvedCancellationOptions = portsOrArgs.cancellationOptions;
      resolvedStartOptions = portsOrArgs.startOptions;
    } else {
      ports = portsOrArgs;
      resolvedCancellationOptions = cancellationOptions;
      resolvedStartOptions = startOptions;
    }
    const portsToCheck = await this.getPortsToCheck(ports);
    await this.syncPendingStoppedEvents();
    resolvedCancellationOptions ??= {};
    const containerGetTimeout = resolvedCancellationOptions.instanceGetTimeoutMS ?? TIMEOUT_TO_GET_CONTAINER_MS;
    const pollInterval = resolvedCancellationOptions.waitInterval ?? INSTANCE_POLL_INTERVAL_MS;
    const containerGetRetries = Math.ceil(containerGetTimeout / pollInterval);
    const waitOptions = {
      signal: resolvedCancellationOptions.abort,
      retries: containerGetRetries,
      waitInterval: pollInterval,
      portToCheck: portsToCheck[0]
    };
    const triesUsed = await this.startContainerIfNotRunning(waitOptions, resolvedStartOptions);
    const totalPortReadyTries = Math.ceil((resolvedCancellationOptions.portReadyTimeoutMS ?? TIMEOUT_TO_GET_PORTS_MS) / pollInterval);
    let triesLeft = totalPortReadyTries - triesUsed;
    for (const port of portsToCheck) {
      triesLeft = await this.waitForPort({
        signal: resolvedCancellationOptions.abort,
        waitInterval: pollInterval,
        retries: triesLeft,
        portToCheck: port
      });
    }
    this.setupMonitorCallbacks();
    await this.ctx.blockConcurrencyWhile(async () => {
      await this.state.setHealthy();
      await this.onStart();
    });
  }
  /**
   *
   * Waits for a specified port to be ready
   *
   * Returns the number of tries used to get the port, or throws if it couldn't get the port within the specified retry limits.
   *
   * @param waitOptions -
   * - `portToCheck`: The port number to check
   * - `abort`: Optional AbortSignal to cancel waiting
   * - `retries`: Number of retries before giving up (default: TRIES_TO_GET_PORTS)
   * - `waitInterval`: Interval between retries in milliseconds (default: INSTANCE_POLL_INTERVAL_MS)
   */
  async waitForPort(waitOptions) {
    const port = waitOptions.portToCheck;
    const tcpPort = this.container.getTcpPort(port);
    const abortedSignal = new Promise((res) => {
      waitOptions.signal?.addEventListener("abort", () => {
        res(true);
      });
    });
    const pollInterval = waitOptions.waitInterval ?? INSTANCE_POLL_INTERVAL_MS;
    const tries = waitOptions.retries ?? Math.ceil(TIMEOUT_TO_GET_PORTS_MS / pollInterval);
    for (let i = 0; i < tries; i++) {
      try {
        const combinedSignal = addTimeoutSignal(waitOptions.signal, PING_TIMEOUT_MS);
        await tcpPort.fetch(`http://${this.pingEndpoint}`, { signal: combinedSignal });
        break;
      } catch (e) {
        const errorMessage = e instanceof Error ? e.message : String(e);
        if (!this.container.running) {
          try {
            await this.onError(new Error(`Container crashed while checking for ports, did you start the container and setup the entrypoint correctly?`));
          } catch {
          }
          throw e;
        }
        if (i === tries - 1) {
          try {
            await this.onError(`Failed to verify port ${port} is available after ${(i + 1) * pollInterval}ms, last error: ${errorMessage}`);
          } catch {
          }
          throw e;
        }
        await Promise.any([
          new Promise((resolve) => setTimeout(resolve, pollInterval)),
          abortedSignal
        ]);
        if (waitOptions.signal?.aborted) {
          throw new Error("Container request aborted.", { cause: e });
        }
      }
    }
    return tries;
  }
  // =======================
  //     LIFECYCLE HOOKS
  // =======================
  /**
   * Send a signal to the container.
   * @param signal - The signal to send to the container (default: 15 for SIGTERM)
   */
  async stop(signal = "SIGTERM") {
    if (this.container.running) {
      this.container.signal(typeof signal === "string" ? signalToNumbers[signal] : signal);
    }
    await this.syncPendingStoppedEvents();
  }
  /**
   * Destroys the container with a SIGKILL. Triggers onStop.
   */
  async destroy() {
    await this.container.destroy();
  }
  /**
   * Lifecycle method called when container starts successfully
   * Override this method in subclasses to handle container start events
   */
  onStart() {
  }
  /**
   * Lifecycle method called when container shuts down
   * Override this method in subclasses to handle Container stopped events
   * @param params - Object containing exitCode and reason for the stop
   */
  onStop(params) {
    void params;
  }
  /**
   * Lifecycle method called when the container is running, and the activity timeout
   * expiration (set by `sleepAfter`) has been reached.
   *
   * If you want to shutdown the container, you should call this.stop() here
   *
   * By default, this method calls `this.stop()`
   */
  async onActivityExpired() {
    console.log("Activity expired, signalling container to stop");
    if (!this.container.running) {
      return;
    }
    await this.stop();
  }
  /**
   * Error handler for container errors
   * Override this method in subclasses to handle container errors
   * @param error - The error that occurred
   * @returns Can return any value or throw the error
   */
  onError(error) {
    console.error("Container error:", error);
    throw error;
  }
  /**
   * Renew the container's activity timeout
   *
   * Call this method whenever there is activity on the container
   */
  renewActivityTimeout() {
    const timeoutInMs = parseTimeExpression(this.sleepAfter) * 1e3;
    this.sleepAfterMs = Date.now() + timeoutInMs;
  }
  /**
   * Decrement the inflight request counter.
   * When the counter transitions to 0, renew the activity timeout so the
   * inactivity window starts fresh from the moment the last request completes.
   */
  decrementInflight() {
    this.inflightRequests = Math.max(0, this.inflightRequests - 1);
    if (this.inflightRequests === 0) {
      this.renewActivityTimeout();
    }
  }
  // ==================
  //     SCHEDULING
  // ==================
  /**
   * Schedule a task to be executed in the future.
   *
   * We strongly recommend using this instead of the `alarm` handler.
   *
   * @template T Type of the payload data
   * @param when When to execute the task (Date object or number of seconds delay)
   * @param callback Name of the method to call
   * @param payload Data to pass to the callback
   * @returns Schedule object representing the scheduled task
   */
  async schedule(when, callback, payload) {
    const id = generateId(9);
    if (typeof callback !== "string") {
      throw new Error("Callback must be a string (method name)");
    }
    if (typeof this[callback] !== "function") {
      throw new Error(`this.${callback} is not a function`);
    }
    if (when instanceof Date) {
      const timestamp = Math.floor(when.getTime() / 1e3);
      this.sql`
        INSERT OR REPLACE INTO container_schedules (id, callback, payload, type, time)
        VALUES (${id}, ${callback}, ${JSON.stringify(payload)}, 'scheduled', ${timestamp})
      `;
      await this.scheduleNextAlarm();
      return {
        taskId: id,
        callback,
        payload,
        time: timestamp,
        type: "scheduled"
      };
    }
    if (typeof when === "number") {
      const time = Math.floor(Date.now() / 1e3 + when);
      this.sql`
        INSERT OR REPLACE INTO container_schedules (id, callback, payload, type, delayInSeconds, time)
        VALUES (${id}, ${callback}, ${JSON.stringify(payload)}, 'delayed', ${when}, ${time})
      `;
      await this.scheduleNextAlarm();
      return {
        taskId: id,
        callback,
        payload,
        delayInSeconds: when,
        time,
        type: "delayed"
      };
    }
    throw new Error("Invalid schedule type. 'when' must be a Date or number of seconds");
  }
  // ============
  //     HTTP
  // ============
  /**
   * Send a request to the container (HTTP or WebSocket) using standard fetch API signature
   *
   * This method handles HTTP requests to the container.
   *
   * WebSocket requests done outside the DO won't work until https://github.com/cloudflare/workerd/issues/2319 is addressed.
   * Until then, please use `switchPort` + `fetch()`.
   *
   * Method supports multiple signatures to match standard fetch API:
   * - containerFetch(request: Request, port?: number)
   * - containerFetch(url: string | URL, init?: RequestInit, port?: number)
   *
   * Starts the container if not already running, and waits for the target port to be ready.
   *
   * @returns A Response from the container
   */
  async containerFetch(requestOrUrl, portOrInit, portParam) {
    const { request, port } = this.requestAndPortFromContainerFetchArgs(requestOrUrl, portOrInit, portParam);
    const state = await this.state.getState();
    if (!this.container.running || state.status !== "healthy") {
      try {
        await this.startAndWaitForPorts(port, { abort: request.signal });
      } catch (e) {
        if (isNoInstanceError(e)) {
          return new Response("There is no Container instance available at this time.\nThis is likely because you have reached your max concurrent instance count (set in wrangler config) or are you currently provisioning the Container.\nIf you are deploying your Container for the first time, check your dashboard to see provisioning status, this may take a few minutes.", { status: 503 });
        }
        if (isRateLimitedError(e)) {
          return new Response(e instanceof Error ? e.message : String(e), { status: 429 });
        }
        return new Response(`Failed to start container: ${e instanceof Error ? e.message : String(e)}`, {
          status: 500
        });
      }
    }
    const tcpPort = this.container.getTcpPort(port);
    const containerUrl = request.url.replace("https:", "http:");
    this.inflightRequests++;
    try {
      this.renewActivityTimeout();
      const res = await tcpPort.fetch(containerUrl, request);
      if (res.webSocket !== null) {
        const containerWs = res.webSocket;
        const [client, server] = Object.values(new WebSocketPair());
        let settled = false;
        const settleInflight = /* @__PURE__ */ __name(() => {
          if (!settled) {
            settled = true;
            this.decrementInflight();
          }
        }, "settleInflight");
        containerWs.accept();
        server.accept();
        server.addEventListener("message", async (event) => {
          this.renewActivityTimeout();
          try {
            const data = event.data instanceof Blob ? await event.data.arrayBuffer() : event.data;
            containerWs.send(data);
          } catch {
            server.close(1011, "Failed to forward message to container");
          }
        });
        containerWs.addEventListener("message", async (event) => {
          this.renewActivityTimeout();
          try {
            const data = event.data instanceof Blob ? await event.data.arrayBuffer() : event.data;
            server.send(data);
          } catch {
            containerWs.close(1011, "Failed to forward message to client");
          }
        });
        server.addEventListener("close", (event) => {
          settleInflight();
          const code = event.code === 1005 || event.code === 1006 ? 1e3 : event.code;
          containerWs.close(code, event.reason);
        });
        containerWs.addEventListener("close", (event) => {
          settleInflight();
          const code = event.code === 1005 || event.code === 1006 ? 1e3 : event.code;
          server.close(code, event.reason);
        });
        server.addEventListener("error", () => {
          settleInflight();
          containerWs.close(1011, "Client WebSocket error");
        });
        containerWs.addEventListener("error", () => {
          settleInflight();
          server.close(1011, "Container WebSocket error");
        });
        return new Response(null, { status: res.status, webSocket: client, headers: res.headers });
      }
      if (res.body !== null) {
        const { readable, writable } = new IdentityTransformStream();
        res.body?.pipeTo(writable).finally(() => {
          this.decrementInflight();
        });
        return new Response(readable, res);
      }
      this.decrementInflight();
      return res;
    } catch (e) {
      this.decrementInflight();
      if (!(e instanceof Error)) {
        throw e;
      }
      if (e.message.includes("Network connection lost.")) {
        return new Response("Container suddenly disconnected, try again", { status: 500 });
      }
      console.error(`Error proxying request to container ${this.ctx.id}:`, e);
      return new Response(`Error proxying request to container: ${e instanceof Error ? e.message : String(e)}`, { status: 500 });
    }
  }
  /**
   *
   * Fetch handler on the Container class.
   * By default this forwards all requests to the container by calling `containerFetch`.
   * Use `switchPort` to specify which port on the container to target, or this will use `defaultPort`.
   * @param request The request to handle
   */
  async fetch(request) {
    if (this.defaultPort === void 0 && !request.headers.has("cf-container-target-port")) {
      throw new Error("No port configured for this container. Set the `defaultPort` in your Container subclass, or specify a port with `container.fetch(switchPort(request, port))`.");
    }
    let portValue = this.defaultPort;
    if (request.headers.has("cf-container-target-port")) {
      const portFromHeaders = parseInt(request.headers.get("cf-container-target-port") ?? "");
      if (isNaN(portFromHeaders)) {
        throw new Error("port value from switchPort is not a number");
      } else {
        portValue = portFromHeaders;
      }
    }
    return await this.containerFetch(request, portValue);
  }
  // ===============================
  // ===============================
  //     PRIVATE METHODS & ATTRS
  // ===============================
  // ===============================
  // ==========================
  //     PRIVATE ATTRIBUTES
  // ==========================
  container;
  // onStopCalled will be true when we are in the middle of an onStop call
  onStopCalled = false;
  state;
  monitor;
  // Coalesces concurrent calls to startContainerIfNotRunning so we never
  // call `this.container.start()` twice. Without this guard, two requests
  // racing the readiness path can both pass the `if (this.container.running)`
  // early-return (each yielding the DO input gate at storage awaits) and
  // both reach the synchronous workerd `start()`, causing the second to
  // throw "start() cannot be called on a container that is already running."
  // See https://github.com/cloudflare/containers/issues/173.
  startInFlight;
  monitoredPromise;
  sleepAfterMs = 0;
  inflightRequests = 0;
  // Outbound interception runtime overrides (passed through ContainerProxy props)
  outboundByHostOverrides = {};
  outboundHandlerOverride;
  // Only set when the user calls setAllowedHosts/setDeniedHosts at runtime
  allowedHostsOverride;
  deniedHostsOverride;
  // The runtime does not expose a way to remove outbound interceptions yet, so
  // once we promote an instance to intercept-all we must keep using it.
  hasInterceptAllRegistration = false;
  // ==========================
  //     GENERAL HELPERS
  // ==========================
  /**
   * Validates that a method name exists in the outboundHandlers registry for this class.
   * @throws Error if the method name is not found
   */
  validateOutboundHandlerMethodName(methodName) {
    const handlers = outboundHandlersRegistry.get(this.constructor.name);
    if (!handlers || !(methodName in handlers)) {
      throw new Error(`Outbound handler method '${methodName}' not found in outboundHandlers for ${this.constructor.name}`);
    }
  }
  get effectiveAllowedHosts() {
    return this.allowedHostsOverride ?? this.allowedHosts;
  }
  get effectiveDeniedHosts() {
    return this.deniedHostsOverride ?? this.deniedHosts;
  }
  getOutboundConfiguration() {
    return {
      outboundByHostOverrides: Object.keys(this.outboundByHostOverrides).length > 0 ? this.outboundByHostOverrides : void 0,
      outboundHandlerOverride: this.outboundHandlerOverride,
      allowedHosts: this.effectiveAllowedHosts,
      deniedHosts: this.effectiveDeniedHosts,
      hasInterceptAllRegistration: this.hasInterceptAllRegistration || void 0
    };
  }
  persistOutboundConfiguration(configuration) {
    this.ctx.storage.kv.put(OUTBOUND_CONFIGURATION_KEY, {
      ...configuration,
      allowedHosts: this.allowedHostsOverride,
      deniedHosts: this.deniedHostsOverride
    });
  }
  restoreOutboundConfiguration() {
    const configuration = this.ctx.storage.kv.get(OUTBOUND_CONFIGURATION_KEY);
    if (!configuration) {
      return void 0;
    }
    this.outboundHandlerOverride = void 0;
    if (configuration.outboundHandlerOverride !== void 0) {
      try {
        this.validateOutboundHandlerMethodName(configuration.outboundHandlerOverride.method);
        this.outboundHandlerOverride = configuration.outboundHandlerOverride;
      } catch (error) {
        console.warn("Ignoring invalid persisted outbound handler override:", error);
      }
    }
    this.outboundByHostOverrides = {};
    for (const [hostname, override] of Object.entries(configuration.outboundByHostOverrides ?? {})) {
      try {
        this.validateOutboundHandlerMethodName(override.method);
        this.outboundByHostOverrides[hostname] = override;
      } catch (error) {
        console.warn(`Ignoring invalid persisted outbound override for ${hostname}:`, error);
      }
    }
    this.hasInterceptAllRegistration = configuration.hasInterceptAllRegistration === true;
    if (configuration.allowedHosts) {
      this.allowedHostsOverride = configuration.allowedHosts;
    }
    if (configuration.deniedHosts) {
      this.deniedHostsOverride = configuration.deniedHosts;
    }
    return this.getOutboundConfiguration();
  }
  /**
   * Returns true if a catch-all outbound HTTP interception is needed.
   * This is the case when a static `outbound` handler or a runtime
   * `outboundHandlerOverride` (catch-all) is configured.
   * When false, we only intercept specific hosts to avoid overhead.
   */
  needsCatchAllInterception() {
    const ctor = this.constructor;
    return ctor.outbound !== void 0 || this.outboundHandlerOverride !== void 0;
  }
  hasMutableOutboundConfiguration() {
    return Object.keys(this.outboundByHostOverrides).length > 0 || this.allowedHostsOverride !== void 0 || this.deniedHostsOverride !== void 0;
  }
  shouldInterceptAllOutbound() {
    return this.hasInterceptAllRegistration || this.needsCatchAllInterception() || this.effectiveAllowedHosts !== void 0 || this.effectiveDeniedHosts !== void 0 || this.hasMutableOutboundConfiguration();
  }
  getStaticOutboundByHostKeys() {
    const ctor = this.constructor;
    return ctor.outboundByHost ? Object.keys(ctor.outboundByHost) : [];
  }
  /**
   * Collects all hostnames that need per-host outbound interception.
   * This path is only used for the narrow optimized case where outbound
   * handling is static and host-specific.
   */
  getHostsToIntercept() {
    const hosts = /* @__PURE__ */ new Set();
    const ctor = this.constructor;
    if (ctor.outboundByHost) {
      for (const hostname of Object.keys(ctor.outboundByHost)) {
        hosts.add(hostname);
      }
    }
    for (const hostname of Object.keys(this.outboundByHostOverrides)) {
      hosts.add(hostname);
    }
    return [...hosts];
  }
  async refreshOutboundInterception() {
    if (!this.usingInterception) {
      return;
    }
    this.applyOutboundInterceptionPromise = this.applyOutboundInterception();
    await this.applyOutboundInterceptionPromise;
  }
  /**
   * Applies (or re-applies) outbound HTTP interception with the current
   * default registries + runtime overrides passed through ContainerProxy props.
   *
   * Uses per-host interception only for static host-specific outbound handlers.
   * As soon as the config needs to evaluate all hosts (catch-all outbound,
   * allow/deny lists, or runtime-mutated outbound config), we promote the
   * container to intercept-all and keep it there until the instance restarts.
   *
   * When `interceptHttps` is enabled, also applies HTTPS interception:
   * - Intercept-all mode: `interceptOutboundHttps('*', ...)` for all HTTPS traffic
   * - Per-host mode: `interceptOutboundHttps(host, ...)` for each known host
   */
  async applyOutboundInterception() {
    const ctx = this.ctx;
    if (ctx.exports === void 0) {
      throw new Error("ctx.exports is undefined, please try to update your compatibility date or export ContainerProxy from the containers package in your worker entrypoint");
    }
    if (ctx.exports.ContainerProxy === void 0) {
      throw new Error("ctx.exports.ContainerProxy is undefined, export ContainerProxy from the containers package in your worker entrypoint");
    }
    const interceptAll = this.shouldInterceptAllOutbound();
    if (interceptAll) {
      this.hasInterceptAllRegistration = interceptAll;
    }
    const outboundConfiguration = this.getOutboundConfiguration();
    this.persistOutboundConfiguration(outboundConfiguration);
    const hosts = this.getHostsToIntercept();
    const props = {
      enableInternet: this.enableInternet,
      containerId: this.ctx.id.toString(),
      className: this.constructor.name,
      outboundByHostOverrides: outboundConfiguration.outboundByHostOverrides,
      outboundHandlerOverride: outboundConfiguration.outboundHandlerOverride,
      allowedHosts: outboundConfiguration.allowedHosts,
      deniedHosts: outboundConfiguration.deniedHosts,
      interceptAll
    };
    const fetcher = ctx.exports.ContainerProxy({
      props
    });
    if (interceptAll) {
      for (const host of this.getStaticOutboundByHostKeys()) {
        await this.container.interceptOutboundHttp(host, fetcher);
        if (this.interceptHttps) {
          await this.container.interceptOutboundHttps(host, fetcher);
        }
      }
      if (this.interceptHttps) {
        await this.container.interceptOutboundHttps("*", fetcher);
      }
      await this.container.interceptAllOutboundHttp(fetcher);
    } else {
      for (const host of hosts) {
        await this.container.interceptOutboundHttp(host, fetcher);
        if (this.interceptHttps) {
          await this.container.interceptOutboundHttps(host, fetcher);
        }
      }
    }
  }
  /**
   * Execute SQL queries against the Container's database
   */
  sql(strings, ...values) {
    const query = strings.reduce((acc, str, i) => acc + str + (i < values.length ? "?" : ""), "");
    return [...this.ctx.storage.sql.exec(query, ...values)];
  }
  requestAndPortFromContainerFetchArgs(requestOrUrl, portOrInit, portParam) {
    let request;
    let port;
    if (requestOrUrl instanceof Request) {
      request = requestOrUrl;
      port = typeof portOrInit === "number" ? portOrInit : void 0;
    } else {
      const url = typeof requestOrUrl === "string" ? requestOrUrl : requestOrUrl.toString();
      const init = typeof portOrInit === "number" ? {} : portOrInit || {};
      port = typeof portOrInit === "number" ? portOrInit : typeof portParam === "number" ? portParam : void 0;
      request = new Request(url, init);
    }
    port ??= this.defaultPort;
    if (port === void 0) {
      throw new Error("No port specified for container fetch. Set defaultPort or specify a port parameter.");
    }
    return { request, port };
  }
  /**
   *
   * The method prioritizes port sources in this order:
   * 1. Ports specified directly in the method call
   * 2. `requiredPorts` class property (if set)
   * 3. `defaultPort` (if neither of the above is specified)
   * 4. Falls back to port 33 if none of the above are set
   */
  async getPortsToCheck(overridePorts) {
    if (overridePorts !== void 0) {
      return Array.isArray(overridePorts) ? overridePorts : [overridePorts];
    }
    if (this.requiredPorts && this.requiredPorts.length > 0) {
      return [...this.requiredPorts];
    }
    return [this.defaultPort ?? FALLBACK_PORT_TO_CHECK];
  }
  // ===========================================
  //     CONTAINER INTERACTION & MONITORING
  // ===========================================
  /**
   * Tries to start a container if it's not already running
   * Returns the number of tries used
   */
  async startContainerIfNotRunning(waitOptions, options) {
    if (this.startInFlight) {
      return this.startInFlight;
    }
    if (this.container.running) {
      if (!this.monitor) {
        this.monitor = this.container.monitor();
      }
      return 0;
    }
    const startPromise = this.doStartContainer(waitOptions, options);
    this.startInFlight = startPromise;
    try {
      return await startPromise;
    } finally {
      if (this.startInFlight === startPromise) {
        this.startInFlight = void 0;
      }
    }
  }
  async doStartContainer(waitOptions, options) {
    const abortedSignal = new Promise((res) => {
      waitOptions.signal?.addEventListener("abort", () => {
        res(true);
      });
    });
    const pollInterval = waitOptions.waitInterval ?? INSTANCE_POLL_INTERVAL_MS;
    const totalTries = waitOptions.retries ?? Math.ceil(TIMEOUT_TO_GET_CONTAINER_MS / pollInterval);
    for (let tries = 0; tries < totalTries; tries++) {
      const envVars = options?.envVars ?? this.envVars;
      const entrypoint = options?.entrypoint ?? this.entrypoint;
      const enableInternet = options?.enableInternet ?? this.enableInternet;
      const labels = options?.labels ?? this.labels;
      const startConfig = {
        enableInternet
      };
      if (envVars && Object.keys(envVars).length > 0)
        startConfig.env = envVars;
      if (entrypoint)
        startConfig.entrypoint = entrypoint;
      if (labels && Object.keys(labels).length > 0)
        startConfig.labels = labels;
      this.renewActivityTimeout();
      const handleError = /* @__PURE__ */ __name(async () => {
        const err = await this.monitor?.catch((err2) => err2);
        if (typeof err === "number") {
          const toThrow = new Error(`Container exited before we could determine the container health, exit code: ${err}`);
          await this.state.setStoppedWithCode(err);
          this.monitor = void 0;
          try {
            await this.onError(toThrow);
          } catch {
          }
          throw toThrow;
        } else if (!isNoInstanceError(err)) {
          await this.state.setStopped();
          this.monitor = void 0;
          try {
            await this.onError(err);
          } catch {
          }
          throw err;
        }
      }, "handleError");
      if (tries > 0 && !this.container.running) {
        await handleError();
      }
      await this.scheduleNextAlarm();
      if (!this.container.running) {
        await this.refreshOutboundInterception();
        this.container.start(startConfig);
        this.monitor = this.container.monitor();
        await this.state.setRunning();
      } else {
        await this.scheduleNextAlarm();
      }
      this.renewActivityTimeout();
      const port = this.container.getTcpPort(waitOptions.portToCheck);
      try {
        const combinedSignal = addTimeoutSignal(waitOptions.signal, PING_TIMEOUT_MS);
        await port.fetch("http://containerstarthealthcheck", { signal: combinedSignal });
        return tries;
      } catch (error) {
        if (isNotListeningError(error) && this.container.running) {
          return tries;
        }
        if (!this.container.running && isNotListeningError(error)) {
          await handleError();
        }
        await Promise.any([
          new Promise((res) => setTimeout(res, waitOptions.waitInterval)),
          abortedSignal
        ]);
        if (waitOptions.signal?.aborted) {
          throw new Error("Aborted waiting for container to start as we received a cancellation signal", { cause: error });
        }
        if (totalTries === tries + 1) {
          if (error instanceof Error && error.message.includes("Network connection lost")) {
            this.ctx.abort();
          }
          await handleError();
          await this.state.setStopped();
          this.monitor = void 0;
          throw new Error(NO_CONTAINER_INSTANCE_ERROR, { cause: error });
        }
        continue;
      }
    }
    throw new Error(`Container did not start after ${totalTries * pollInterval}ms`);
  }
  setupMonitorCallbacks() {
    const monitor = this.monitor;
    if (!monitor || this.monitoredPromise === monitor) {
      return;
    }
    this.monitoredPromise = monitor;
    monitor.then(async () => {
      await this.ctx.blockConcurrencyWhile(async () => {
        if (this.monitor === monitor) {
          await this.state.setStoppedWithCode(0);
        }
      });
    }).catch(async (error) => {
      if (this.monitor !== monitor) {
        return;
      }
      if (isNoInstanceError(error)) {
        await this.ctx.blockConcurrencyWhile(async () => {
          if (this.monitor === monitor) {
            await this.state.setStopped();
          }
        });
        return;
      }
      const exitCode = getExitCodeFromError(error);
      if (exitCode !== null) {
        await this.ctx.blockConcurrencyWhile(async () => {
          if (this.monitor === monitor) {
            await this.state.setStoppedWithCode(exitCode);
          }
        });
        return;
      }
      await this.ctx.blockConcurrencyWhile(async () => {
        if (this.monitor === monitor) {
          await this.state.setStopped();
        }
      });
      if (this.monitor !== monitor) {
        return;
      }
      try {
        await this.onError(error);
      } catch {
      }
    }).finally(() => {
      if (this.monitor !== monitor) {
        return;
      }
      this.monitoredPromise = void 0;
      this.monitor = void 0;
      if (this.timeout) {
        if (this.resolve)
          this.resolve();
        clearTimeout(this.timeout);
      }
    });
  }
  deleteSchedules(name) {
    this.sql`DELETE FROM container_schedules WHERE callback = ${name}`;
  }
  // ============================
  //     ALARMS AND SCHEDULES
  // ============================
  /**
   * Method called when an alarm fires
   * Executes any scheduled tasks that are due
   */
  async alarm(alarmProps) {
    if (alarmProps !== void 0 && alarmProps.isRetry && alarmProps.retryCount > MAX_ALARM_RETRIES) {
      const scheduleCount = Number(this.sql`SELECT COUNT(*) as count FROM container_schedules`[0]?.count) || 0;
      const hasScheduledTasks = scheduleCount > 0;
      if (hasScheduledTasks || this.container.running) {
        await this.scheduleNextAlarm();
      }
      return;
    }
    const prevAlarm = Date.now();
    await this.ctx.storage.setAlarm(prevAlarm);
    await this.ctx.storage.sync();
    const result = this.sql`
         SELECT * FROM container_schedules;
       `;
    let minTime = Date.now() + 3 * 60 * 1e3;
    const now = Date.now() / 1e3;
    for (const row of result) {
      if (row.time > now) {
        continue;
      }
      const callback = this[row.callback];
      if (!callback || typeof callback !== "function") {
        console.error(`Callback ${row.callback} not found or is not a function`);
        continue;
      }
      const schedule = this.getSchedule(row.id);
      try {
        const payload = row.payload ? JSON.parse(row.payload) : void 0;
        await callback.call(this, payload, await schedule);
      } catch (e) {
        console.error(`Error executing scheduled callback "${row.callback}":`, e);
      }
      this.sql`DELETE FROM container_schedules WHERE id = ${row.id}`;
    }
    const resultForMinTime = this.sql`
         SELECT * FROM container_schedules;
       `;
    const minTimeFromSchedules = Math.min(...resultForMinTime.map((r) => r.time * 1e3));
    if (!this.container.running) {
      await this.syncPendingStoppedEvents();
      if (resultForMinTime.length == 0) {
        await this.ctx.storage.deleteAlarm();
      } else {
        await this.ctx.storage.setAlarm(minTimeFromSchedules);
      }
      return;
    }
    if (this.isActivityExpired()) {
      await this.onActivityExpired();
      this.renewActivityTimeout();
      return;
    }
    minTime = Math.min(minTimeFromSchedules, minTime, this.sleepAfterMs);
    const timeout = Math.max(0, minTime - Date.now());
    await new Promise((resolve) => {
      this.resolve = resolve;
      if (!this.container.running) {
        resolve();
        return;
      }
      this.timeout = setTimeout(() => {
        resolve();
      }, timeout);
    });
    await this.ctx.storage.setAlarm(Date.now());
  }
  timeout;
  resolve;
  // synchronises container state with the container source of truth to process events
  async syncPendingStoppedEvents() {
    const state = await this.state.getState();
    if (!this.container.running && (state.status === "healthy" || state.status === "running")) {
      await this.callOnStop({ exitCode: 0, reason: "exit" }, state);
      return;
    }
    if (!this.container.running && state.status === "stopped_with_code") {
      await this.callOnStop({ exitCode: state.exitCode ?? 0, reason: "exit" }, state);
      return;
    }
  }
  async callOnStop(onStopParams, stateBeforeOnStop) {
    if (this.onStopCalled) {
      return;
    }
    this.onStopCalled = true;
    const promise = this.onStop(onStopParams);
    if (promise instanceof Promise) {
      await promise.finally(() => {
        this.onStopCalled = false;
      });
    } else {
      this.onStopCalled = false;
    }
    await this.state.setStoppedIfUnchanged(stateBeforeOnStop);
  }
  /**
   * Schedule the next alarm based on upcoming tasks
   */
  async scheduleNextAlarm(ms = 1e3) {
    const nextTime = ms + Date.now();
    if (this.timeout) {
      if (this.resolve)
        this.resolve();
      clearTimeout(this.timeout);
    }
    await this.ctx.storage.setAlarm(nextTime);
    await this.ctx.storage.sync();
  }
  async listSchedules(name) {
    const result = this.sql`
      SELECT * FROM container_schedules WHERE callback = ${name} LIMIT 1
    `;
    if (!result || result.length === 0) {
      return [];
    }
    return result.map(this.toSchedule);
  }
  toSchedule(schedule) {
    let payload;
    try {
      payload = JSON.parse(schedule.payload);
    } catch (e) {
      console.error(`Error parsing payload for schedule ${schedule.id}:`, e);
      payload = void 0;
    }
    if (schedule.type === "delayed") {
      return {
        taskId: schedule.id,
        callback: schedule.callback,
        payload,
        type: "delayed",
        time: schedule.time,
        delayInSeconds: schedule.delayInSeconds
      };
    }
    return {
      taskId: schedule.id,
      callback: schedule.callback,
      payload,
      type: "scheduled",
      time: schedule.time
    };
  }
  /**
   * Get a scheduled task by ID
   * @template T Type of the payload data
   * @param id ID of the scheduled task
   * @returns The Schedule object or undefined if not found
   */
  async getSchedule(id) {
    const result = this.sql`
      SELECT * FROM container_schedules WHERE id = ${id} LIMIT 1
    `;
    if (!result || result.length === 0) {
      return void 0;
    }
    const schedule = result[0];
    return this.toSchedule(schedule);
  }
  isActivityExpired() {
    if (this.inflightRequests > 0) {
      this.renewActivityTimeout();
      return false;
    }
    return this.sleepAfterMs <= Date.now();
  }
};

// index.js
var PuzzleApiContainer = class extends Container {
  static {
    __name(this, "PuzzleApiContainer");
  }
  defaultPort = 8080;
};
var index_default = {
  async fetch(request, env) {
    const id = env.PUZZLE_API.idFromName("primary");
    const stub = env.PUZZLE_API.get(id);
    return stub.fetch(request);
  }
};
export {
  PuzzleApiContainer,
  index_default as default
};
//# sourceMappingURL=index.js.map

--d0e2974efaa7f4c3e177c9326a919f0f983a964e16b400cd56de923d73c7
Content-Disposition: form-data; name="index.js.map"; filename="index.js.map"
Content-Type: application/source-map

{"version":3,"file":"index.js","sources":["node_modules\\@cloudflare\\containers\\src\\lib\\helpers.ts","node_modules\\@cloudflare\\containers\\src\\lib\\container.ts","index.js"],"sourcesContent":["","","import { Container } from \"@cloudflare/containers\";\n\nexport class PuzzleApiContainer extends Container {\n  defaultPort = 8080;\n}\n\nexport default {\n  async fetch(request, env) {\n    const id = env.PUZZLE_API.idFromName(\"primary\");\n    const stub = env.PUZZLE_API.get(id);\n    return stub.fetch(request);\n  },\n};\n"],"names":["err"],"mappings":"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"}