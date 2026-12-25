export interface MenuOptions {
  env?: NodeJS.ProcessEnv;
  platform?: string;
  root: string;
  node?: string;
}
export function addMenuEntry(options: MenuOptions): { ok: boolean; message: string };
export function removeMenuEntry(options: { env?: NodeJS.ProcessEnv }): { ok: boolean; message: string };
export function offerMenuEntry(options: MenuOptions & { dataDir: string; interactive: boolean; ask: (question: string) => Promise<string>; say?: (line: string) => void }): Promise<void>;
