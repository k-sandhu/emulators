// Bootstrap synthetic credentials; the vendor package owns the entire MCP wire protocol.
import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(fileURLToPath(import.meta.url));
const servers = JSON.parse(await readFile(resolve(root, 'servers.json'), 'utf8'));
const provider = process.env.MCP_PROVIDER;
const pin = servers[provider];
if (!pin) throw new Error('MCP_PROVIDER must select a pinned local server');
const base = process.env.EMULATORS_URL || 'http://emulators';
const response = await fetch(`${base}/${provider}/_emulator/info`, { signal: AbortSignal.timeout(15000) });
if (!response.ok) throw new Error(`Emulator bootstrap failed (${response.status})`);
const info = await response.json();
if (info.name !== provider) throw new Error('Emulator provider does not match the MCP selection');
const env = { ...process.env };
const args = [...pin.arguments];
if (provider === 'notion') {
  env.NOTION_TOKEN = info.credentials.internal_token;
  // 2.5.2 omits a version default on comments; its supported header setting
  // also enables the March markdown API without modifying upstream code.
  env.OPENAPI_MCP_HEADERS = JSON.stringify({
    Authorization: `Bearer ${info.credentials.internal_token}`,
    'Notion-Version': '2026-03-11',
  });
  delete env.BASE_URL;
}
if (provider === 'xero') {
  env.XERO_CLIENT_ID = info.credentials.client_id;
  env.XERO_CLIENT_SECRET = info.credentials.client_secret;
  delete env.XERO_CLIENT_BEARER_TOKEN;
}
if (provider === 'twilio') {
  const tokenResponse = await fetch(`${base}/twilio/_emulator/tokens`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    signal: AbortSignal.timeout(15000),
  });
  if (!tokenResponse.ok) throw new Error(`Twilio bootstrap failed (${tokenResponse.status})`);
  const token = await tokenResponse.json();
  args.unshift(`${token.account_sid}/${token.api_key_sid}:${token.api_key_secret}`);
}
const packageRoot = process.env.MCP_PACKAGE_ROOT || root;
const installed = JSON.parse(await readFile(resolve(packageRoot, 'node_modules', pin.package, 'package.json'), 'utf8'));
if (installed.version !== pin.version) throw new Error('Installed MCP package does not match the pinned version');
const child = spawn(process.execPath, [resolve(packageRoot, pin.entrypoint), ...args], { stdio: 'inherit', env });
for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, () => child.kill(signal));
child.on('error', () => { process.stderr.write('Unable to start the pinned MCP process\n'); process.exitCode = 1; });
child.on('exit', (code) => { process.exitCode = code ?? 1; });
