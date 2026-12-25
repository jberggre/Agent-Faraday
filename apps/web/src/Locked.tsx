import { useState } from "react";
import { enterWith, type Browser } from "./letIn.ts";

export function Locked({ browser, onIn }: { browser: Browser; onIn: () => void }) {
  const [typed, setTyped] = useState("");
  const [problem, setProblem] = useState("");
  const enter = async (): Promise<void> => {
    setProblem("");
    try {
      if (await enterWith(typed, browser)) onIn();
      else setProblem("That didn't work. A code works once, for ten minutes.");
    } catch {
      setProblem("Faraday did not answer. Check that it is running.");
    }
  };
  return (
    <div className="fa-boot">
      <div className="fa-boot-inner">
        <h1>This browser isn't let in yet</h1>
        <p>On the computer Faraday runs on, choose <strong>Open Faraday</strong> from the apps menu if you added it. Or run <code className="fa-inline-code">node bin/faraday.mjs open</code> in Faraday&apos;s folder, then use the link it prints.</p>
        <p className="fa-muted">You only do this once in each browser. After that your bookmark works.</p>
        <form
          style={{ display: "flex", flexDirection: "column", gap: "0.6rem", alignItems: "center" }}
          onSubmit={(event) => {
            event.preventDefault();
            void enter();
          }}
        >
          <input
            type="password"
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            placeholder="Or paste a link, a code or a paired device's key" /* placeholder-ok: a real hint in an input box */
            aria-label="Link, code or device key"
            autoComplete="off"
            size={44}
          />
          <button type="submit" disabled={!typed.trim()}>Let me in</button>
        </form>
        {problem ? <p className="fa-boot-error">{problem}</p> : null}
      </div>
    </div>
  );
}
