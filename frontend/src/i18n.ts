import type { Locale } from "./types";
import { GENERATED_MESSAGES } from "./generated_messages";

export function t(
  locale: Locale,
  key: string,
  vars?: Record<string, string | number>
): string {
  const table = GENERATED_MESSAGES[locale] || GENERATED_MESSAGES.en;
  let text = table[key] ?? GENERATED_MESSAGES.en[key] ?? key;
  if (vars) {
    for (const [k, v] of Object.entries(vars)) {
      text = text.replaceAll(`{${k}}`, String(v));
    }
  }
  return text;
}

export function formatTimestamp(locale: Locale, iso?: string | null): string {
  if (!iso) return t(locale, "common.none");
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  try {
    return new Intl.DateTimeFormat(locale === "fr" ? "fr-CA" : "en-CA", {
      dateStyle: "medium",
      timeStyle: "medium",
    }).format(date);
  } catch {
    return iso;
  }
}

export function formatNumber(locale: Locale, val: number): string {
  try {
    return new Intl.NumberFormat(locale === "fr" ? "fr-CA" : "en-CA").format(val);
  } catch {
    return String(val);
  }
}
