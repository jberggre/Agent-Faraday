// Wiring between the secret store and the rest of the kernel. SecretStore keeps no state in memory,
// so a new instance on the same data folder always reads the saved file.
import type { ConfigStore } from "../config.ts";
import { clearNeedsSignIn, storeThenEnv } from "../models.ts";
import type { KeyLookup } from "../models.ts";
import { registerSecrets } from "../secretScrub.ts";
import { SecretStore } from "./secretStore.ts";

// Key lookup for the gateway (store first, then environment). Registers every stored value for redaction.
export function openSecretKeys(dataDir: string): KeyLookup {
  const store = new SecretStore(dataDir);
  registerSecrets(store.ids().map((id) => store.get(id) ?? ""));
  return storeThenEnv(store);
}

// Saves a provider key, redacts it from later log and audit text, and ends "needs sign-in" for
// every provider that uses this secret.
export function saveProviderKey(dataDir: string, config: ConfigStore, id: string, value: string): void {
  const store = new SecretStore(dataDir);
  store.set(id, value);
  registerSecrets([store.get(id) ?? ""]);
  for (const provider of config.config.models.providers) {
    if (provider.secretId === id) clearNeedsSignIn(provider.id);
  }
}
