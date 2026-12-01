import type { BrandProfile, ThemeMode } from "./types";

const TOKEN_VAR_MAP: Record<string, string> = {
  paper: "--paper",
  paper_deep: "--paper-deep",
  paper_ink: "--paper-ink",
  ink: "--ink",
  ink_90: "--ink-90",
  ink_80: "--ink-80",
  ink_60: "--ink-60",
  ink_40: "--ink-40",
  ink_20: "--ink-20",
  ink_10: "--ink-10",
  border_control: "--border-control",
  accent: "--accent",
  accent_ink: "--accent-ink",
  accent_wash: "--accent-wash",
  forest: "--forest",
  forest_wash: "--forest-wash",
  ochre: "--ochre",
  ochre_wash: "--ochre-wash",
  deepblue: "--deepblue",
  deepblue_wash: "--deepblue-wash",
};

export function resolveEffectiveMode(mode: ThemeMode): "light" | "dark" {
  if (mode === "light" || mode === "dark") return mode;
  if (typeof window !== "undefined" && window.matchMedia) {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  return "light";
}

export function applyBrandAndTheme(profile: BrandProfile | null, mode: ThemeMode): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.setAttribute("data-theme", mode);

  if (!profile) return;
  const resolved = resolveEffectiveMode(mode);
  const tokens = resolved === "dark" ? profile.dark_tokens : profile.light_tokens;
  if (!tokens) return;

  for (const [tokenKey, cssVar] of Object.entries(TOKEN_VAR_MAP)) {
    const val = tokens[tokenKey];
    if (typeof val === "string" && val.trim()) {
      root.style.setProperty(cssVar, val.trim());
    }
  }
}
