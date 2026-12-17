import { createClient } from "@/libs/supabase/server";
import { isClaimant } from "@/libs/auth/claimant";
import AuthProvider from "@/providers/AuthProvider";
import ClaimantProvider from "@/providers/ClaimantProvider";
import MobilePageContainer from "@/app/components/MobilePageContainer";
import AppHeader from "@/app/components/AppHeader";
import BottomNavigation from "@/app/components/BottomNavigation";
import ClaimantHome from "@/app/_components/ClaimantHome";
import PublicHome from "@/app/_components/PublicHome";

export default async function Page() {
  const { data } = await (await createClient()).auth.getUser();
  const user = data.user;
  if (!user || !isClaimant(user)) return <PublicHome showSignIn={!user} />;

  return <AuthProvider initialUser={user}>
    <ClaimantProvider userId={user.id}>
      <MobilePageContainer>
        <AppHeader />
        <div className="flex-1"><ClaimantHome /></div>
        <BottomNavigation />
      </MobilePageContainer>
    </ClaimantProvider>
  </AuthProvider>;
}
