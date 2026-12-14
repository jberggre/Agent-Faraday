/** Modal dialog lifecycle, focus management, and keyboard trapping controller. */

import { findMark as defaultFindMark, focusMark as defaultFocusMark } from "../latest.js";

const MODAL_DIALOG_SELECTOR =
  ".fa-modal-backdrop .fa-modal, .fa-modal-backdrop .fa-modal-card, .fa-modal-backdrop .fa-wizard-card, .fa-modal-backdrop .fa-studio-modal";

const MODAL_FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

/**
 * Create a modal controller managing open/close state, transient reset,
 * focus restoration, and Escape/Tab focus trapping.
 */
export function createModalController({
  root,
  state,
  render,
  focusMark = defaultFocusMark,
  findMark = defaultFindMark,
  closeTeamPanel,
}) {
  let lastModalTrigger = null;
  let lastModalTriggerMark = null;

  function activeModalDialog() {
    return root?.querySelector?.(MODAL_DIALOG_SELECTOR) || null;
  }

  function modalFocusableElements(dialog) {
    if (!dialog?.querySelectorAll) return [];
    return Array.from(dialog.querySelectorAll(MODAL_FOCUSABLE_SELECTOR)).filter((el) => {
      if (!el || el.disabled || el.hasAttribute?.("hidden") || el.closest?.("[hidden]")) return false;
      if (el.getAttribute?.("aria-hidden") === "true") return false;
      const style = globalThis.getComputedStyle?.(el);
      if (style && (style.display === "none" || style.visibility === "hidden")) return false;
      return true;
    });
  }

  function focusActiveModal() {
    const dialog = activeModalDialog();
    if (!dialog) return;
    const doc = root?.ownerDocument || globalThis.document;
    if (doc?.activeElement && dialog.contains?.(doc.activeElement) && doc.activeElement !== dialog) {
      return;
    }
    const focusables = modalFocusableElements(dialog);
    const target = focusables[0] || dialog.querySelector?.('h1, h2, h3, [data-action="close-modal"]') || dialog;
    if (target === dialog && !dialog.hasAttribute?.("tabindex")) {
      dialog.setAttribute?.("tabindex", "-1");
    } else if (
      target?.tagName
      && !["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA"].includes(target.tagName.toUpperCase())
      && !target.hasAttribute?.("tabindex")
    ) {
      target.setAttribute?.("tabindex", "-1");
    }
    target?.focus?.({ preventScroll: true });
  }

  function openModal(name, triggerEl = null) {
    const doc = root?.ownerDocument || globalThis.document;
    const candidate = triggerEl || doc?.activeElement || null;
    if (!state.activeModal || !candidate?.closest?.(".fa-modal-backdrop")) {
      lastModalTrigger = candidate;
      lastModalTriggerMark = candidate && root?.contains?.(candidate) ? focusMark(root, candidate) : null;
    }
    state.activeModal = name;
    render();
    if (root?.querySelector) {
      const schedule = typeof globalThis.requestAnimationFrame === "function"
        ? globalThis.requestAnimationFrame.bind(globalThis)
        : (fn) => Promise.resolve().then(fn);
      schedule(() => {
        if (state.activeModal === name) focusActiveModal();
      });
    }
  }

  function resetModalTransientState(modal = state.activeModal) {
    if (modal === "import") {
      state.errors.create = "";
      state.errors.add = "";
      state.errors.find = "";
      state.errors.found = "";
    } else if (modal === "signin") {
      state.signin = null;
    } else if (modal === "settings") {
      state.modelShopTarget = "";
    }
  }

  function closeActiveModal() {
    if (state.activeModal === "site-studio") {
      if (state.siteStudio?.dirty && !(globalThis.confirm?.("Discard unsaved Site Studio changes?") ?? true)) {
        return false;
      }
      state.siteStudio = null;
    } else {
      resetModalTransientState(state.activeModal);
    }
    state.activeModal = "";
    const trigger = lastModalTrigger;
    const triggerMark = lastModalTriggerMark;
    lastModalTrigger = null;
    lastModalTriggerMark = null;
    render();
    if (trigger?.isConnected && typeof trigger.focus === "function") {
      trigger.focus({ preventScroll: true });
    } else if (triggerMark && root) {
      const restored = findMark(root, triggerMark, (value) => (globalThis.CSS?.escape ? globalThis.CSS.escape(value) : value));
      if (restored && !restored.disabled) restored.focus?.({ preventScroll: true });
    }
    return true;
  }

  function onDocumentKeyDown(event) {
    if (!state.activeModal) {
      if (event.key === "Escape" && state.teamSelected && typeof closeTeamPanel === "function") {
        const target = event.target;
        if (!target || !root?.contains?.(target)) closeTeamPanel();
      }
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault?.();
      closeActiveModal();
      return;
    }
    if (event.key !== "Tab") return;
    const dialog = activeModalDialog();
    if (!dialog) return;
    const focusables = modalFocusableElements(dialog);
    if (!focusables.length) {
      event.preventDefault?.();
      if (!dialog.hasAttribute?.("tabindex")) dialog.setAttribute?.("tabindex", "-1");
      dialog.focus?.({ preventScroll: true });
      return;
    }
    const doc = root?.ownerDocument || globalThis.document;
    const active = doc?.activeElement;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (event.shiftKey) {
      if (!dialog.contains?.(active) || active === first || active === dialog) {
        event.preventDefault?.();
        last.focus?.({ preventScroll: true });
      }
    } else if (!dialog.contains?.(active) || active === last) {
      event.preventDefault?.();
      first.focus?.({ preventScroll: true });
    }
  }

  globalThis.document?.addEventListener?.("keydown", onDocumentKeyDown);

  function destroy() {
    globalThis.document?.removeEventListener?.("keydown", onDocumentKeyDown);
  }

  return {
    activeModalDialog,
    modalFocusableElements,
    focusActiveModal,
    openModal,
    resetModalTransientState,
    closeActiveModal,
    destroy,
  };
}
