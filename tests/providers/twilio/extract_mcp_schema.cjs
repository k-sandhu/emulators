// Reproduce API metadata from the npm-locked official specification. No runtime npm dependency.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const root = path.resolve(__dirname, '../../..');
const yaml = require(path.join(root, 'docker/mcp/twilio/node_modules/js-yaml'));
const source = 'docker/mcp/twilio/node_modules/@twilio-alpha/mcp/twilio-oai/spec/yaml/twilio_api_v2010.yaml';
const bytes = fs.readFileSync(path.join(root, source));
const spec = yaml.load(bytes.toString('utf8'));
const contract = JSON.parse(fs.readFileSync(path.join(root, 'docker/mcp/twilio/contract.json')));
const tools = new Set(contract.tools.tools.map(t => t.name.split('--')[1]));
const needed = new Set();
function clean(value) {
  if (Array.isArray(value)) return value.map(clean);
  if (!value || typeof value !== 'object') return value;
  if (value.$ref) needed.add(value.$ref.split('/').pop());
  return Object.fromEntries(Object.entries(value)
    .filter(([key]) => !['description', 'title', 'x-twilio', 'example', 'examples'].includes(key))
    .map(([key, item]) => [key, clean(item)]));
}
const operations = {};
for (const [route, methods] of Object.entries(spec.paths)) {
  for (const [method, operation] of Object.entries(methods)) {
    const name = operation.operationId;
    if (!tools.has(name)) continue;
    const [status, response] = Object.entries(operation.responses)[0];
    let model = response.content?.['application/json']?.schema || {};
    let key = null;
    if (name.startsWith('List')) {
      const resolved = model.$ref ? spec.components.schemas[model.$ref.split('/').pop()] : model;
      const array = Object.entries(resolved.properties || {}).find(([, field]) => field.type === 'array');
      if (array) { key = array[0]; model = array[1].items; }
    }
    operations[name] = { path: route, method: method.toUpperCase(), status: Number(status), key,
      model: clean(model), body: clean(operation.requestBody?.content?.['application/x-www-form-urlencoded']?.schema || {}),
      parameters: clean(operation.parameters || []) };
  }
}
const schemas = {};
for (const key of needed) schemas[key] = clean(spec.components.schemas[key]);
const output = { source: '@twilio-alpha/mcp@0.7.0/twilio-oai/spec/yaml/twilio_api_v2010.yaml',
  source_sha256: crypto.createHash('sha256').update(bytes).digest('hex'), schemas, operations };
fs.writeFileSync(path.join(root, 'src/emulators/providers/twilio/api_v2010.json'), JSON.stringify(output, null, 2) + '\n');
