import type { Tone } from "../components/ui";

export function recipeStatusLabel(status: string): string {
  if (status === "confirmed") return "Confirmed";
  if (status === "community") return "Community";
  return "Unverified";
}

export function recipeStatusTone(status: string): Tone {
  if (status === "confirmed") return "gain";
  if (status === "unverified") return "warning";
  return "neutral";
}
