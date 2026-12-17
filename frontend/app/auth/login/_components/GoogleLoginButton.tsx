"use client";

import Button from "@/app/components/Button";
import Image from "next/image";
import { useAuth } from "@/hooks/useAuth";

export default function GoogleLoginButton({ next }: { next: string }) {
  const { isLoading, error, signInWithGoogle } = useAuth();
  return <div className="space-y-3">
    <Button type="button" variant="plain" className="google-button w-full gap-3 text-[16px] font-semibold"
      disabled={isLoading} onClick={() => void signInWithGoogle(next)}>
      {/* Google's approved multicolor G is served locally. */}
      <Image src="/google-g-logo.png" alt="" width={20} height={20} />
      {isLoading ? "Connecting…" : "Continue with Google"}
    </Button>
    {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
  </div>;
}
