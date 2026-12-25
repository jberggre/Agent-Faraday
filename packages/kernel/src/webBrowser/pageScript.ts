// Runs in a world of its own inside the page: it sees the same document as the page but not the page's JavaScript,
// so the page cannot change what Faraday reads by replacing built-in functions. Kept as text so no build step
// touches it. What it returns is still written by the page, so none of it is trusted or obeyed.

export interface FormField {
  name: string;
  value: string;
  /** Not visible on the page. It is sent with the rest. */
  hidden: boolean;
}

export interface ElementFacts {
  kind: string;
  label: string;
  /** The words a button or link shows, which may differ from the name it gives itself. */
  words?: string;
  value: string;
  href: string;
  checked: boolean;
  /** A password, payment or sign-in code box. Faraday never types there. */
  secret: boolean;
  /** Clicking it submits a form. */
  submits: boolean;
  file: boolean;
  search: boolean;
  form: { method: string; action: string; fields: FormField[]; more: number } | null;
}

export interface Collected {
  facts: ElementFacts[];
  text: string;
  asksSignIn: boolean;
}

export interface Point {
  x: number;
  y: number;
  covered: boolean;
}

export const LIBRARY = `(() => {
  if (globalThis.far) return true;
  const SECRET = /pass(word|wd|code|phrase)|mot de passe|passwort|kennwort|contrase|senha|wachtwoord|\\u043f\\u0430\\u0440\\u043e\\u043b|\\u5bc6\\u7801|\\u30d1\\u30b9\\u30ef|\\bpin\\b|cvv|cvc|card.?num|credit.?card|cardholder|expir|iban|routing|account.?num|\\bssn\\b|social.?sec|\\botp\\b|one.?time|verif|security.?(code|answer|question)|maiden|recovery|secret|token|api.?key|(?<!(post|zip|promo|coupon|discount|country|area|dialing|referral|currency|language|product|item)[ -_]?)\\bcode\\b/i;
  const clean = (s, n) => String(s || "").replace(/\\s+/g, " ").trim().slice(0, n || 80);
  const wasSecret = new WeakSet();
  // A form's own fields can take the names of its methods ("elements", "getAttribute"), so ask the prototypes.
  const attr = (el, name) => Element.prototype.getAttribute.call(el, name);
  const elementsOf = Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, "elements").get;
  const labelText = (el) => (el.labels && el.labels[0] && el.labels[0].innerText) || (attr(el, "aria-labelledby") || "").split(/\\s+/).map((id) => (id && document.getElementById(id) || {}).textContent || "").join(" ").trim();
  const isButtonInput = (el) => el.tagName === "INPUT" && /^(submit|button|reset|image)$/i.test(el.type);
  const wordsOf = (el) => /^(SELECT|TEXTAREA)$/.test(el.tagName) || (el.tagName === "INPUT" && !isButtonInput(el)) || el.isContentEditable ? ""
    : clean(isButtonInput(el) ? el.value || el.alt : [el.innerText, ...Array.from(Element.prototype.querySelectorAll.call(el, "img[alt]"), (img) => img.alt)].join(" "), 200);
  // Characters that reorder text would let a name read as something else on the card.
  const plain = (s) => s.replace(/[\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069]/g, "").replace(/[\\u201c\\u201d]/g, "'");
  const labelOf = (el) => {
    const named = el.getAttribute("aria-label") || labelText(el);
    const isButton = isButtonInput(el);
    const own = /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) ? (isButton ? el.value || el.alt : el.placeholder || el.name) : el.innerText || (el.querySelector("img[alt]") || {}).alt; // placeholder-ok
    return plain(clean(named || own || el.title || el.getAttribute("name") || el.id));
  };
  const isSecret = (el) => {
    if (!/^(INPUT|TEXTAREA)$/.test(el.tagName) && !el.isContentEditable) return false;
    if (/^(checkbox|radio|submit|button|reset|image|file)$/.test(el.type)) return false;
    const words = [el.name, el.id, el.placeholder, el.title, el.getAttribute("aria-label"), labelText(el)].join(" "); // placeholder-ok
    // "sms_code" and "authCode" are read as two words each.
    const apart = words.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/[_.\\-\\[\\]]+/g, " ");
    const secret = wasSecret.has(el) || el.type === "password" || /(^|\\s)(cc-|current-password|new-password|one-time-code)/i.test(el.getAttribute("autocomplete") || "") || SECRET.test(words) || SECRET.test(apart) || getComputedStyle(el).webkitTextSecurity !== "none" || (el.inputMode === "numeric" && el.maxLength > 0 && el.maxLength <= 8);
    // A box that was once a password box stays one, after "show password" too.
    if (secret) wasSecret.add(el);
    return secret;
  };
  const valueOf = (el) => {
    if (isSecret(el)) return el.value ? "(hidden)" : "";
    if (el.tagName === "SELECT") return clean(el.selectedOptions[0] && el.selectedOptions[0].text);
    if (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && !/^(checkbox|radio|submit|button|reset|image|file)$/.test(el.type))) return clean(el.value, 4000);
    return "";
  };
  const kindOf = (el) => {
    const role = el.getAttribute("role");
    if (el.tagName === "A") return "link";
    if (el.tagName === "SELECT") return "list";
    if (el.tagName === "TEXTAREA" || el.isContentEditable) return "box";
    if (el.tagName === "INPUT") return /^(checkbox|radio)$/.test(el.type) ? el.type : /^(submit|button|reset|image)$/.test(el.type) ? "button" : el.type === "file" ? "upload" : "box";
    return role && role !== "button" ? role : "button";
  };
  // What the form would really send for a field, which is not always what the page shows.
  const sentValue = (f) => {
    const also = (v) => " (sends \u201c" + clean(v, 300) + "\u201d)";
    if (f.type === "hidden") return clean(f.value, 4000);
    if (/^(checkbox|radio)$/.test(f.type)) return "ticked" + (f.value === "on" ? "" : also(f.value));
    if (f.tagName === "SELECT") return isSecret(f) ? "(hidden)" : Array.from(f.selectedOptions, (o) => clean(o.text) + (o.value.trim() === o.text.trim() ? "" : also(o.value))).join(", ");
    if (/^(INPUT|TEXTAREA)$/.test(f.tagName)) return valueOf(f);
    return /^(FIELDSET|OUTPUT|OBJECT)$/.test(f.tagName) ? "" : "(set by the page's own code)";
  };
  const describe = (el) => {
    const owner = el.form || Element.prototype.closest.call(el, "form");
    const form = owner instanceof HTMLFormElement ? owner : null;
    const tag = el.tagName;
    const type = (attr(el, "type") || "").toLowerCase();
    const submits = !!form && ((tag === "BUTTON" && (type === "" || type === "submit")) || (tag === "INPUT" && /^(submit|image)$/.test(type)));
    const search = !!(Element.prototype.closest.call(el, "[role=search]") || el.type === "search" || (form && (attr(form, "role") === "search" || Element.prototype.querySelector.call(form, "input[type=search]") || /search/i.test(attr(form, "action") || ""))));
    const all = form ? Array.from(elementsOf.call(form)) : [];
    // Enter in a box presses the form's first button, which may send it somewhere else.
    const button = submits ? el : all.find((f) => (f.tagName === "BUTTON" && f.type === "submit") || (f.tagName === "INPUT" && f.type === "submit"));
    const fields = all.map((f) => ({ f, name: f.name || attr(f, "name") }))
      .filter(({ f, name }) => name && !/^(submit|button|reset|image)$/.test(f.type) && (!/^(checkbox|radio)$/.test(f.type) || f.checked))
      .map(({ f, name }) => ({ name: clean(name, 40), value: sentValue(f), hidden: f.type === "hidden" }));
    if (submits && el.name) fields.push({ name: clean(el.name, 40), value: clean(el.value, 300), hidden: false });
    return {
      kind: kindOf(el),
      label: labelOf(el),
      words: plain(wordsOf(el)),
      value: valueOf(el),
      href: tag === "A" ? String(el.href || "") : "",
      checked: !!el.checked,
      secret: isSecret(el),
      submits,
      file: el.type === "file",
      search,
      form: form ? {
        method: ((button && attr(button, "formmethod")) || attr(form, "method") || "get").toLowerCase(),
        action: new URL((button && attr(button, "formaction")) || attr(form, "action") || location.href, document.baseURI).href,
        fields: fields.slice(0, 300),
        more: Math.max(0, fields.length - 300),
      } : null,
    };
  };
  const visible = (el) => {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return box.width > 1 && box.height > 1 && style.visibility !== "hidden" && style.display !== "none" && style.opacity !== "0";
  };
  let found = [];
  const at = (i) => {
    const el = found[i];
    if (!el || !el.isConnected) throw new Error("gone");
    return el;
  };
  globalThis.far = {
    collect: () => {
      found = Array.from(document.querySelectorAll("a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=option],[role=switch],[onclick],[contenteditable=true]"))
        .filter((el) => !el.disabled && visible(el)).slice(0, 400);
      return { facts: found.map(describe), text: (document.body ? document.body.innerText : "").replace(/[ \\t]+/g, " ").replace(/\\n\\s*\\n+/g, "\\n").slice(0, 60000), asksSignIn: found.some((el) => el.type === "password") };
    },
    describe: (i) => describe(at(i)),
    point: (i) => {
      const el = at(i);
      el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      const box = el.getClientRects()[0] || el.getBoundingClientRect();
      const x = box.left + box.width / 2;
      const y = box.top + box.height / 2;
      const hit = document.elementFromPoint(x, y);
      return { x, y, covered: !hit || !(el === hit || el.contains(hit) || Array.from(el.labels || []).some((label) => label.contains(hit))) };
    },
    focus: (i) => {
      const el = at(i);
      el.focus();
      if (el.select) el.select();
      else getSelection().selectAllChildren(el);
      return true;
    },
    choose: (i, text) => {
      const el = at(i);
      const option = Array.from(el.options).find((o) => o.text.trim() === text.trim()) || Array.from(el.options).find((o) => o.value === text);
      if (!option) throw new Error("no such choice");
      el.value = option.value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    },
  };
  return true;
})()`;
