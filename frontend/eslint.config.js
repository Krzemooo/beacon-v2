import js from "@eslint/js";
import jsxA11y from "eslint-plugin-jsx-a11y";
import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

// Flat config (ESLint 9). Not type-aware on purpose: `tsc` already does the type checking, and
// skipping the type information keeps the lint run to a couple of seconds.
export default tseslint.config(
  // Build output and the two generated API files are never linted.
  { ignores: ["dist/", "src/api/schema.d.ts", "src/api/openapi.json"] },
  {
    files: ["**/*.{ts,tsx}"],
    extends: [js.configs.recommended, tseslint.configs.recommended, jsxA11y.flatConfigs.recommended],
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "error",
    },
  },
);
