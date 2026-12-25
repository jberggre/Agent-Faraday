type Run = (args: string[]) => boolean;
interface Options {
  env?: Record<string, string | undefined>;
  platform?: string;
  root: string;
  node?: string;
  run?: Run;
}
export interface AutostartResult {
  ok: boolean;
  message: string;
}
export function otherServices(env?: Record<string, string | undefined>, enabledOnly?: boolean): string[];
export function addAutostart(options: Options): AutostartResult;
export function removeAutostart(options: { env?: Record<string, string | undefined>; run?: Run }): AutostartResult;
export function offerAutostart(options: Options & { interactive: boolean; ask: (text: string) => Promise<string>; say?: (text: string) => void; dataDir: string }): Promise<void>;
