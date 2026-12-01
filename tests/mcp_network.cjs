// Test-only replacement for Docker DNS routing. Every connection stays on loopback.
const net = require('node:net');
const connect = net.Socket.prototype.connect;
const hosts = new Set(JSON.parse(process.env.MCP_TEST_HOSTS));
net.Socket.prototype.connect = function (...args) {
  const normalized = net._normalizeArgs(Array.isArray(args[0]) ? args[0] : args);
  const options = { ...normalized[0] };
  const host = options.host || options.hostname || 'localhost';
  if (hosts.has(host)) {
    options.host = '127.0.0.1';
    options.port = Number(options.port) === 443 ? Number(process.env.MCP_TEST_TLS_PORT) : Number(process.env.MCP_TEST_HTTP_PORT);
  } else if (!(['127.0.0.1', 'localhost', '::1'].includes(host) &&
      [process.env.MCP_TEST_HTTP_PORT, process.env.MCP_TEST_TLS_PORT].includes(String(options.port)))) {
    queueMicrotask(() => this.destroy(new Error('MCP test blocked a non-emulator connection')));
    return this;
  }
  return connect.call(this, options, normalized[1]);
};
