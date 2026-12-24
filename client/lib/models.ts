// Single source of truth for selectable chat models (mirror of server catalog).
// The provider is derived from the selected model; the user never picks it.

export interface ChatModel {
  id: string;
  provider: "groq" | "gemini";
  label: string;
}

export const CHAT_MODELS: ChatModel[] = [
  {"id": "openai/gpt-oss-120b", "provider": "groq", "label": "GPT-OSS 120B (Groq)"},
    {"id": "openai/gpt-oss-20b", "provider": "groq", "label": "GPT-OSS 20B (Groq)"},
    {"id": "gemini-4-hydrogen", "provider": "gemini", "label": "Gemini 4 Hydrogen"},
    {"id": "gemini-3.8-flash", "provider": "gemini", "label": "Gemini 3.8 Flash"},
    {"id": "gemini-3.5-flash-lite", "provider": "gemini", "label": "Gemini 3.5 Flash Lite"},

];

// Used when nothing has been selected yet.
export const DEFAULT_CHAT_MODEL = "gemini-3.8-flash";

// localStorage keys: per-conversation choice + global "last used" fallback.
export const MODEL_STORAGE_PREFIX = "unravel:model:";
export const MODEL_DEFAULT_KEY = "unravel:model:default";

export function getStoredModel(conversationId: string | null): string {
  if (typeof window === "undefined") return DEFAULT_CHAT_MODEL;
  const perConvo = conversationId
    ? window.localStorage.getItem(MODEL_STORAGE_PREFIX + conversationId)
    : null;
  const fallback = window.localStorage.getItem(MODEL_DEFAULT_KEY);
  return perConvo || fallback || DEFAULT_CHAT_MODEL;
}

export function storeModel(conversationId: string | null, modelId: string): void {
  if (typeof window === "undefined") return;
  if (conversationId) {
    window.localStorage.setItem(MODEL_STORAGE_PREFIX + conversationId, modelId);
  }
  window.localStorage.setItem(MODEL_DEFAULT_KEY, modelId);
}