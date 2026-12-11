import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createModelGateway } from '../agent_runtime/model_gateway.js';

function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'lab-model-gateway-'));
  const configPath = path.join(dir, 'model-config.json');
  const modelsPath = path.join(dir, 'pi-models.json');
  fs.writeFileSync(configPath, JSON.stringify({
    providers: [
      { id: 'healthy', name: 'Healthy', baseUrl: 'http://healthy/v1', api: 'openai', apiKey: 'secret' },
      { id: 'broken', name: 'Broken', baseUrl: 'http://broken/v1', api: 'openai', apiKey: 'secret2' },
    ],
  }), 'utf-8');

  let calls = 0;
  const fetchImpl = async (url) => {
    calls += 1;
    if (String(url).startsWith('http://healthy')) {
      return {
        ok: true, status: 200,
        json: async () => ({
          data: [
            { id: 'model-a', context_window: 131072, max_output_tokens: 8192, input_modalities: ['text', 'image'] },
            { id: 'model-b', max_model_len: 32768 },
          ],
        }),
      };
    }
    return { ok: false, status: 503, json: async () => ({}) };
  };
  const gateway = createModelGateway({ configPath, modelsPath, fetchImpl, cacheMs: 60000, timeoutMs: 1000 });
  return { dir, configPath, modelsPath, gateway, calls: () => calls };
}

test('model catalog records health and never exposes api keys', async () => {
  const { gateway } = fixture();
  const catalog = await gateway.catalog();

  assert.deepEqual(catalog.models.map(m => `${m.provider}/${m.modelId}`), [
    'healthy/model-a', 'healthy/model-b',
  ]);
  const healthy = catalog.providers.find(p => p.id === 'healthy');
  const broken = catalog.providers.find(p => p.id === 'broken');
  assert.equal(healthy.healthy, true);
  assert.equal(healthy.models[0].contextWindow, 131072);
  assert.equal(broken.healthy, false);
  assert.match(broken.error, /HTTP 503/);
  assert.equal(JSON.stringify(catalog).includes('secret'), false);
});

test('resolve falls back to the requested provider, then the first healthy model', async () => {
  const { gateway } = fixture();
  const exact = await gateway.resolve('healthy', 'model-a');
  assert.equal(exact.fallback, false);
  assert.equal(exact.modelId, 'model-a');

  const sameProvider = await gateway.resolve('healthy', 'missing-model');
  assert.equal(sameProvider.fallback, true);
  assert.equal(sameProvider.provider, 'healthy');
  assert.equal(sameProvider.modelId, 'model-a');

  const otherProvider = await gateway.resolve('broken', 'anything');
  assert.equal(otherProvider.fallback, true);
  assert.equal(otherProvider.provider, 'healthy');
  assert.match(otherProvider.reason, /unavailable/);
});

test('runtime models file contains only healthy providers and keeps their key', async () => {
  const { gateway, modelsPath } = fixture();
  const generated = await gateway.writeRuntimeModels(modelsPath);
  assert.equal(generated, modelsPath);
  const payload = JSON.parse(fs.readFileSync(modelsPath, 'utf-8'));
  assert.deepEqual(Object.keys(payload.providers), ['healthy']);
  assert.equal(payload.providers.healthy.apiKey, 'secret');
  assert.equal(payload.providers.healthy.api, 'openai-completions');
  assert.equal(payload.providers.healthy.models.length, 2);
});

test('catalog caches probes and writeProviders invalidates the cache', async () => {
  const { gateway, calls, configPath } = fixture();
  await gateway.catalog();
  const afterFirst = calls();
  await gateway.catalog();
  assert.equal(calls(), afterFirst);

  await gateway.catalog({ refresh: true });
  assert.equal(calls(), afterFirst * 2);

  gateway.writeProviders([
    { id: 'healthy', name: 'Healthy', baseUrl: 'http://healthy/v1', api: 'openai', apiKey: 'secret' },
  ]);
  assert.equal(gateway.sanitizedProviders().length, 1);
  assert.equal(gateway.sanitizedProviders()[0].hasApiKey, true);
  assert.equal(JSON.stringify(gateway.sanitizedProviders()).includes('secret'), false);
  assert.equal(JSON.parse(fs.readFileSync(configPath, 'utf-8')).providers.length, 1);
});
