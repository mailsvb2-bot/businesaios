// Public CTA identifier only. Never store authorization codes, OAuth state, API keys or credentials.
const KEY = "bai.direct.oauth.intake";
const isIntake = (value) => typeof value === "string" && /^cta-[0-9a-f]{16}$/.test(value);

export function rememberDirectOAuthIntake(intakeId) {
  try {
    if (isIntake(intakeId)) sessionStorage.setItem(KEY, intakeId);
  } catch { /* account chooser fallback */ }
}

export function readDirectOAuthIntake() {
  try {
    const value = sessionStorage.getItem(KEY);
    return isIntake(value) ? value : "";
  } catch { return ""; }
}

export function forgetDirectOAuthIntake() {
  try { sessionStorage.removeItem(KEY); } catch { /* unavailable */ }
}
