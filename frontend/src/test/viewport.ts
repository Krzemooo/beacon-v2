import { afterEach, vi } from "vitest";

/**
 * jsdom has no `matchMedia`. This gives the panel one that answers "phone" or
 * "desktop" for any query, so a test can render the phone layout. Call it
 * before rendering; `setViewport` flips the answer and tells the listeners,
 * as a rotation would.
 */
let mobile = false;
const listeners = new Set<() => void>();

export function stubViewport(isMobile: boolean) {
  mobile = isMobile;
  vi.stubGlobal("matchMedia", (query: string) => ({
    media: query,
    get matches() {
      return mobile;
    },
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
  }));
}

export function setViewport(isMobile: boolean) {
  mobile = isMobile;
  listeners.forEach((listener) => listener());
}

afterEach(() => {
  listeners.clear();
  mobile = false;
});
