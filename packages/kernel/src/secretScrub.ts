// Stored secret values (from the secret store) registered at startup and after each save.
// Any scrubSecrets call masks them wherever they appear.
const registeredSecrets = new Set<string>();

const MIN_REGISTERED_LENGTH = 8;

export function registerSecrets(values: string[]): void {
  for (const value of values) {
    const trimmed = value.trim();
    if (trimmed.length >= MIN_REGISTERED_LENGTH) {
      registeredSecrets.add(trimmed);
    }
  }
}

export function scrubSecrets(text: string, extraSecrets: string[] = []): string {
  let result = text;

  // (0) Stored secrets registered through registerSecrets, longest first
  const stored = [...registeredSecrets].sort((a, b) => b.length - a.length);
  for (const secret of stored) {
    result = result.replaceAll(secret, "[redacted]");
  }

  // (1) Known token patterns
  result = result.replace(/\bsk-[A-Za-z0-9_-]{16,}/g, "[hidden]");
  result = result.replace(/gh[ops]_[A-Za-z0-9]{20,}/g, "[hidden]");
  result = result.replace(/AKIA[A-Z0-9]{16}/g, "[hidden]");

  result = result.replace(/github_pat_[A-Za-z0-9_]{20,}/g, "[hidden]");
  result = result.replace(/\bAIza[A-Za-z0-9_-]{30,}/g, "[hidden]");
  result = result.replace(/\bxox[abprs]-[A-Za-z0-9-]{10,}/g, "[hidden]");

  // (2) Bearer token value
  result = result.replace(/Bearer\s+\S+/g, "Bearer [hidden]");

  // (3) name=value or name: value where name contains a secret keyword
  result = result.replace(
    /([A-Za-z0-9_]*(?:key|token|secret|password)[A-Za-z0-9_]*)([=:]\s*)("[^"]*"|'[^']*'|\S+)/gi,
    "$1$2[hidden]"
  );

  // (4) Extra secrets of length >= 4
  for (const secret of extraSecrets) {
    if (secret.length >= 4) {
      result = result.replaceAll(secret, "[hidden]");
    }
  }

  return result;
}