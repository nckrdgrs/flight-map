// ESLint for the map page's scripts (CI job "lint").
//
// The page loads js/ as classic scripts that share one global scope.
// Each file lists, in its header, the names it uses from other files
// (/* global ... */, ":writable" where it assigns to them) and the
// top-level names it gives them (/* exported ... */); names it gives
// out from inside its (() => { ... })() wrapper are the ones in its
// closing Object.assign(globalThis, {...}). no-undef then catches a
// name used but not listed, no-unused-vars a listed name not used,
// and no-redeclare / no-global-assign a clash with a browser global
// or an assignment the header does not allow.
// tests/test_frontend_scope.py checks the headers against each other.
//
// Run:  npm install --no-save --no-package-lock eslint@10 globals@17
//       npx eslint globalmap/js
import globals from "globals";

export default [
  {
    files: ["globalmap/js/**/*.js"],
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "script",
      globals: {...globals.browser, L: "readonly"},
    },
    linterOptions: {reportUnusedDisableDirectives: "error"},
    rules: {
      "no-undef": "error",
      "no-unused-vars": ["error", {vars: "local", caughtErrors: "none"}],
      "no-redeclare": "error",
      "no-global-assign": "error",
    },
  },
  {
    // The logic files also run under Node (tests/js/logic.test.js).
    files: ["globalmap/js/logic/*.js"],
    languageOptions: {globals: {module: "readonly"}},
  },
];
