// ESLint configuration used by CIA (Codebase Intelligence Auditor).
//
// CIA always runs ESLint with THIS file (--config <this file> --no-config-lookup --no-inline-config) so the
// analysed projects' own eslint.config.js / .eslintrc files - which are executable JavaScript and may load
// plugins - are never loaded. Only ESLint's built-in rules are used; no plugins, no custom parsers.
export default [
  {
    ignores: [
      "**/node_modules/**", "**/bower_components/**", "**/vendor/**", "**/dist/**", "**/build/**", "**/out/**",
      "**/coverage/**", "**/.next/**", "**/.nuxt/**", "**/*.min.js", "**/*.bundle.js", "**/*.chunk.js",
    ],
  },
  {
    files: ["**/*.js", "**/*.mjs", "**/*.cjs", "**/*.jsx"],
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "module",
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
    linterOptions: { reportUnusedDisableDirectives: "off" },
    rules: {
      // correctness
      "no-dupe-keys": "error",
      "no-dupe-args": "error",
      "no-duplicate-case": "error",
      "no-unreachable": "error",
      "no-unsafe-finally": "error",
      "no-unsafe-negation": "error",
      "no-self-assign": "error",
      "no-constant-condition": "warn",
      "no-fallthrough": "warn",
      "no-redeclare": "warn",
      "use-isnan": "error",
      "valid-typeof": "error",
      // security-relevant
      "no-eval": "error",
      "no-implied-eval": "error",
      "no-new-func": "error",
      "no-script-url": "warn",
      // maintainability
      "complexity": ["warn", 15],
      "max-depth": ["warn", 5],
      "max-params": ["warn", 7],
      "max-nested-callbacks": ["warn", 4],
      "no-unused-vars": ["warn", { args: "none" }],
      "no-empty": "warn",
      "eqeqeq": ["warn", "smart"],
      "no-var": "off",
      "no-debugger": "warn",
    },
  },
];
