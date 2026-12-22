function readOptionalEnv(value: string | undefined, fallback: string): string {
  const trimmed = value?.trim();
  return trimmed && trimmed.length > 0 ? trimmed : fallback;
}

export const env = {
  apiBaseUrl: readOptionalEnv(import.meta.env.VITE_API_BASE_URL, ""),
} as const;
