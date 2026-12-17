import assert from "node:assert/strict";
import test from "node:test";
import { oauthCallbackUrl, safeLocalPath } from "../libs/auth/redirect.ts";
import { isClaimant } from "../libs/auth/claimant.ts";

test("keeps application paths", () => {
  assert.equal(safeLocalPath("/"), "/");
  assert.equal(safeLocalPath("/home?tab=recent"), "/home?tab=recent");
});

test("Google sign-in uses the exact application callback on the deployed origin", () => {
  assert.equal(oauthCallbackUrl("https://sauli-system.vercel.app"), "https://sauli-system.vercel.app/auth/callback");
  assert.equal(oauthCallbackUrl("http://localhost:3000"), "http://localhost:3000/auth/callback");
});

test("rejects external and protocol-relative destinations", () => {
  for (const input of ["https://evil.example", "//evil.example", "\\evil.example", "/\\evil.example", "javascript:alert(1)", "/safe\nLocation: evil", ["/", "//evil.example"], "/auth/login#again", "/auth/callback", "/admin", "/kiosk-test?from=login"]) {
    assert.equal(safeLocalPath(input), "/");
  }
});

test("claimant access accepts Google and legacy linked identities but not admin or email only", () => {
  assert.equal(isClaimant({ app_metadata: { provider: "google" } }), true);
  assert.equal(isClaimant({ app_metadata: { provider: "facebook" } }), true);
  assert.equal(isClaimant({ app_metadata: { provider: "facebook", providers: ["facebook", "google"] } }), true);
  assert.equal(isClaimant({ app_metadata: { provider: "email", providers: ["google"] } }), true);
  assert.equal(isClaimant({ app_metadata: { provider: "google", sauli_role: "admin" } }), false);
  assert.equal(isClaimant({ app_metadata: { provider: "google", role: "admin" } }), false);
  assert.equal(isClaimant({ app_metadata: { provider: "email" } }), false);
  assert.equal(isClaimant(null), false);
});
