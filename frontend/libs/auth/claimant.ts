type ClaimantUser = {
  app_metadata?: { provider?: unknown; providers?: unknown; sauli_role?: unknown; role?: unknown } | null;
} | null | undefined;

export function isClaimant(user: ClaimantUser): boolean {
  if (!user || user.app_metadata?.sauli_role === "admin" || user.app_metadata?.role === "admin") return false;
  const metadata = user.app_metadata;
  const providers = Array.isArray(metadata?.providers) ? metadata.providers : [];
  return [metadata?.provider, ...providers].some((provider) => provider === "google" || provider === "facebook");
}
