import "@testing-library/jest-dom/vitest";

// jsdom has no `matchMedia`; the panel asks it whether the window is a phone.
// Desktop unless a test says otherwise (test/viewport.ts).
if (typeof window.matchMedia !== "function") {
  window.matchMedia = (query: string) =>
    ({
      media: query,
      matches: false,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }) as unknown as MediaQueryList;
}
