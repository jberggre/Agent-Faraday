import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App.tsx";
import { Locked } from "./Locked.tsx";
import { letIn, type Browser } from "./letIn.ts";
import "./styles.css";

const browser: Browser = {
  location: window.location,
  storage: {
    getItem: (key) => window.localStorage.getItem(key),
    setItem: (key, value) => window.localStorage.setItem(key, value),
    removeItem: (key) => window.localStorage.removeItem(key),
  },
  fetch: (path, init) => window.fetch(path, init),
  forgetHash: () => window.history.replaceState(null, "", window.location.pathname + window.location.search),
  goTo: (url) => window.location.replace(url),
};

const root = createRoot(document.getElementById("root") as HTMLElement);
const show = (inside: boolean): void =>
  root.render(<StrictMode>{inside ? <App /> : <Locked browser={browser} onIn={() => show(true)} />}</StrictMode>);

// A link pasted into a tab that is already here only changes the part after "#".
window.addEventListener("hashchange", () => {
  if (window.location.hash.startsWith("#enter=")) window.location.reload();
});

void letIn(browser).then((state) => {
  if (state !== "moved") show(state === "in");
});
