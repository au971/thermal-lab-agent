/**
 * Model gateway: one place for provider config, model discovery, health and
 * fallback selection. The runtime adapter receives a generated models file;
 * callers never choose a provider/model without going through this module.
 *
 * This is intentionally runtime-independent. The generated file currently uses
 * the Pi/OpenAI-compatible provider schema; a future runtime adapter may ask
 * for a differently shaped file without changing provider config or health.
 */
import fs from 'fs';
import path from 'path';

const DEFAULT_TIMEOUT_MS = 3000;
const DEFAULT_CACHE_MS = 15000;

function normalizeModels(payload) {
  const list = payload?.data || payload?.models || (Array.isArray(payload) ? payload : []);
  return list.map((m) => {
    const contextWindow = Number(
      m.context_window ?? m.max_model_len ?? m.context_length ?? m.max_context_length
    );
    const maxOutput = Number(
      m.max_output_tokens ?? m.max_completion_tokens ?? m.max_output_length
    );
    const modalities = Array.isArray(m.input_modalities)
      ? m.input_modalities
      : (Array.isArray(m.architecture?.input_modalities) ? m.architecture.input_modalities : null);
    return {
      id: String(m.id),
      name: String(m.id),
      reasoning: false,
      input: modalities || ['text', 'image'],
      contextWindow: Number.isFinite(contextWindow) && contextWindow > 0 ? contextWindow : 32768,
      maxTokens: Number.isFinite(maxOutput) && maxOutput > 0 ? Math.min(maxOutput, 8192) : 8192,
    };
  });
}

export function createModelGateway({
  configPath,
  modelsPath,
  fetchImpl = fetch,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  cacheMs = DEFAULT_CACHE_MS,
}) {
  let cache = { at: 0, catalog: null };

  function readConfig() {
    try {
      return JSON.parse(fs.readFileSync(configPath, 'utf-8'));
    } catch {
      return { providers: [] };
    }
  }

  function writeProviders(providers) {
    if (!Array.isArray(providers)) throw new TypeError('providers must be an array');
    fs.mkdirSync(path.dirname(configPath), { recursive: true });
    fs.writeFileSync(configPath, JSON.stringify({ providers }, null, 2), 'utf-8');
    cache = { at: 0, catalog: null };
  }

  function providers() {
    return Array.isArray(readConfig().providers) ? readConfig().providers : [];
  }

  function sanitizedProviders() {
    return providers().map(({ apiKey, ...rest }) => ({ ...rest, hasApiKey: !!apiKey }));
  }

  async function probe(provider) {
    const started = Date.now();
    try {
      const headers = {};
      if (provider.apiKey) headers.Authorization = `Bearer ${provider.apiKey}`;
      const response = await fetchImpl(`${String(provider.baseUrl || '').replace(/\/+$/, '')}/models`, {
        headers,
        signal: AbortSignal.timeout(timeoutMs),
      });
      if (!response.ok) {
        return { id: provider.id, name: provider.name, healthy: false, status: response.status, models: [], error: `HTTP ${response.status}`, latencyMs: Date.now() - started };
      }
      const payload = await response.json();
      const models = normalizeModels(payload);
      return { id: provider.id, name: provider.name, healthy: models.length > 0, status: response.status, models, error: models.length ? null : 'no models', latencyMs: Date.now() - started };
    } catch (error) {
      return { id: provider.id, name: provider.name, healthy: false, status: null, models: [], error: String(error?.message || error), latencyMs: Date.now() - started };
    }
  }

  async function catalog({ refresh = false } = {}) {
    if (!refresh && cache.catalog && Date.now() - cache.at < cacheMs) return cache.catalog;
    const entries = await Promise.all(providers().map(probe));
    const models = [];
    for (const entry of entries) {
      for (const model of entry.models) {
        models.push({
          provider: entry.id, providerName: entry.name,
          modelId: model.id, name: model.name,
        });
      }
    }
    const catalogData = { providers: entries, models, at: new Date().toISOString() };
    cache = { at: Date.now(), catalog: catalogData };
    return catalogData;
  }

  async function writeRuntimeModels(targetPath = modelsPath, { refresh = false } = {}) {
    const data = await catalog({ refresh });
    const byId = new Map(providers().map(p => [p.id, p]));
    const providerPayload = {};
    for (const entry of data.providers) {
      if (!entry.models.length) continue;
      const provider = byId.get(entry.id);
      if (!provider) continue;
      providerPayload[entry.id] = {
        name: provider.name,
        baseUrl: provider.baseUrl,
        apiKey: provider.apiKey || 'dummy',
        api: provider.api === 'anthropic' ? 'anthropic-messages' : 'openai-completions',
        compat: { supportsDeveloperRole: false },
        models: entry.models,
      };
    }
    fs.mkdirSync(path.dirname(targetPath), { recursive: true });
    fs.writeFileSync(targetPath, JSON.stringify({ providers: providerPayload }, null, 2), 'utf-8');
    return targetPath;
  }

  /**
   * Resolve a provider/model. If the requested model is unavailable, choose the
   * first model of the requested provider, then the first healthy provider.
   * The result always says whether a fallback occurred.
   */
  async function resolve(requestedProvider, requestedModel, { refresh = false } = {}) {
    const data = await catalog({ refresh });
    const requested = data.models.find(
      m => m.provider === requestedProvider && m.modelId === requestedModel,
    );
    if (requested) return { ...requested, fallback: false, reason: null };

    const sameProvider = data.models.find(m => m.provider === requestedProvider);
    if (sameProvider) {
      return { ...sameProvider, fallback: true, reason: `requested model ${requestedModel} unavailable; using ${sameProvider.modelId}` };
    }
    const first = data.models[0];
    if (first) {
      return { ...first, fallback: true, reason: `requested provider/model unavailable; using ${first.provider}/${first.modelId}` };
    }
    return { provider: requestedProvider, providerName: null, modelId: requestedModel, name: requestedModel, fallback: true, reason: 'no healthy model catalog available' };
  }

  return {
    readConfig, providers, sanitizedProviders, writeProviders,
    catalog, resolve, writeRuntimeModels,
    configPath, modelsPath,
  };
}
